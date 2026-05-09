#!/usr/bin/env python3
"""Import and compare Vampire Crawlers evolutions from the Steam guide."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Sequence

import lxml.html
import requests

from advisor import DEFAULT_RECIPES, RecipeBook


DEFAULT_GUIDE_URL = "https://steamcommunity.com/sharedfiles/filedetails/?id=3716466231"
HERE = Path(__file__).resolve().parent
DEFAULT_OUTPUT = HERE / "steam_evolutions.json"


def compact(text: str) -> str:
    return "".join(str(text).split())


def split_combo(raw_combo: str, known_lookup: Dict[str, str]) -> List[List[str]]:
    remaining = compact(raw_combo)
    names = sorted(known_lookup, key=len, reverse=True)
    slots: List[List[str]] = []

    while remaining:
        matched = ""
        for name in names:
            if remaining.startswith(name):
                matched = name
                break
        if not matched:
            raise ValueError(f"无法解析组合片段：{remaining!r}，原始组合：{raw_combo!r}")

        remaining = remaining[len(matched) :]
        alternatives = [known_lookup[matched]]
        while remaining.startswith("/"):
            remaining = remaining[1:]
            alt = ""
            for name in names:
                if remaining.startswith(name):
                    alt = name
                    break
            if not alt:
                raise ValueError(f"无法解析组合分支：{remaining!r}，原始组合：{raw_combo!r}")
            alternatives.append(known_lookup[alt])
            remaining = remaining[len(alt) :]
        slots.append(alternatives)

    return slots


def fetch_html(url: str) -> str:
    response = requests.get(url, timeout=30)
    response.raise_for_status()
    return response.text


def parse_evolutions(html: str, recipe_book: RecipeBook) -> List[Dict[str, Any]]:
    root = lxml.html.fromstring(html)
    headings = root.xpath('//div[contains(@class,"bb_h3") and normalize-space()="进化牌一览"]')
    if not headings:
        raise RuntimeError("没有在页面中找到“进化牌一览”。")

    table = headings[0].getnext()
    rows = table.xpath('./div[contains(@class,"bb_table_tr")]')[1:]
    known_lookup: Dict[str, str] = {}
    for name in recipe_book.names | {name for group in recipe_book.groups.values() for name in group}:
        known_lookup[compact(name)] = recipe_book.canonicalize(name)
    for alias_key, canonical in recipe_book.alias_to_name.items():
        known_lookup[compact(alias_key)] = canonical

    evolutions: List[Dict[str, Any]] = []
    for row in rows:
        cells = [" ".join(cell.text_content().split()) for cell in row.xpath('./div[contains(@class,"bb_table_td")]')]
        if len(cells) < 8:
            continue
        result = recipe_book.canonicalize(cells[1])
        combo_raw = cells[7]
        slots = split_combo(combo_raw, known_lookup)
        ingredients: List[Any] = []
        for slot in slots:
            normalized = recipe_book.canonicalize_many(slot)
            ingredients.append(normalized[0] if len(normalized) == 1 else {"any_of": normalized, "label": "/".join(normalized)})
        evolutions.append(
            {
                "result": result,
                "ingredients": ingredients,
                "raw_combo": combo_raw,
                "unlock": cells[3],
                "description": cells[4],
            }
        )
    return evolutions


def slot_options(slot: Any, book: RecipeBook) -> set[str]:
    options, _ = book.parse_ingredient_slot(slot)
    return set(options)


def compare_with_local(evolutions: List[Dict[str, Any]], book: RecipeBook) -> Dict[str, Any]:
    local_by_result = {recipe.result: recipe for recipe in book.recipes}
    missing_results: List[str] = []
    mismatches: List[Dict[str, Any]] = []

    for evo in evolutions:
        local = local_by_result.get(evo["result"])
        if not local:
            missing_results.append(evo["result"])
            continue

        imported_slots = [slot_options(slot, book) for slot in evo["ingredients"]]
        local_slots = [set(slot) for slot in local.ingredients]
        if len(imported_slots) != len(local_slots) or sorted(imported_slots, key=sorted) != sorted(local_slots, key=sorted):
            mismatches.append(
                {
                    "result": evo["result"],
                    "steam": evo["ingredients"],
                    "local": [sorted(slot) for slot in local_slots],
                }
            )

    extra_results = sorted(set(local_by_result) - {evo["result"] for evo in evolutions})
    return {"missing_results": missing_results, "mismatches": mismatches, "extra_results": extra_results}


def main() -> int:
    parser = argparse.ArgumentParser(description="从 Steam 百科导入并校验进化组合")
    parser.add_argument("--url", default=DEFAULT_GUIDE_URL)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--recipes", type=Path, default=DEFAULT_RECIPES)
    parser.add_argument("--check", action="store_true", help="同时和本地 recipes.json 对比")
    args = parser.parse_args()

    recipe_book = RecipeBook(args.recipes)
    evolutions = parse_evolutions(fetch_html(args.url), recipe_book)
    args.output.write_text(json.dumps(evolutions, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"导入 {len(evolutions)} 条进化组合到 {args.output}")

    if args.check:
        report = compare_with_local(evolutions, recipe_book)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if report["missing_results"] or report["mismatches"]:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
