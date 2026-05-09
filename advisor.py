#!/usr/bin/env python3
"""Recommend reward cards for Vampire Crawler style card evolutions.

The reliable core is text based:
    python3 advisor.py --existing "咒缚盒,菠菜,火焰魔杖" --rewards "双鸢宝辎,大蒜,国王圣经"

If OPENAI_API_KEY is set, the optional image mode asks a vision model to read
the screenshots first, then runs the same deterministic recommendation logic:
    python3 advisor.py --recipe-image table.png --existing-image deck.png --rewards-image reward.png
"""

from __future__ import annotations

import argparse
import base64
import difflib
import json
import mimetypes
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from env_loader import load_dotenv


HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")

DEFAULT_RECIPES = HERE / "recipes.json"


@dataclass(frozen=True)
class Recipe:
    ingredients: Tuple[frozenset[str], ...]
    ingredient_labels: Tuple[str, ...]
    result: str
    notes: str = ""


@dataclass
class Recommendation:
    card: str
    score: int
    title: str
    details: List[str]


@dataclass
class EvolutionProgress:
    result: str
    score: int
    ready: bool
    owned: List[str]
    missing: List[str]
    formula: str
    notes: str = ""


def split_cards(raw: Optional[str]) -> List[str]:
    if not raw:
        return []
    normalized = raw.replace("，", ",").replace("、", ",").replace("\n", ",")
    return [part.strip() for part in normalized.split(",") if part.strip()]


def count_text(cards: Sequence[str]) -> str:
    if not cards:
        return "未提供"
    counts = Counter(cards)
    parts = []
    seen: Set[str] = set()
    for card in cards:
        if card in seen:
            continue
        seen.add(card)
        count = counts[card]
        parts.append(f"{card}×{count}" if count > 1 else card)
    return "、".join(parts)


class RecipeBook:
    def __init__(self, recipes_path: Path) -> None:
        data = json.loads(recipes_path.read_text(encoding="utf-8"))
        self.alias_to_name: Dict[str, str] = {}
        self.names: Set[str] = set()

        for canonical, aliases in data.get("aliases", {}).items():
            self.names.add(canonical)
            self.alias_to_name[self._key(canonical)] = canonical
            for alias in aliases:
                self.alias_to_name[self._key(alias)] = canonical

        self.groups: Dict[str, Set[str]] = {}
        for group_name, members in data.get("groups", {}).items():
            if not isinstance(members, list):
                continue
            self.groups[str(group_name)] = set(self.canonicalize(str(member)) for member in members)

        self.recipes: List[Recipe] = []
        for item in data.get("recipes", []):
            parsed = [self.parse_ingredient_slot(slot) for slot in item["ingredients"]]
            ingredients = tuple(slot for slot, _ in parsed)
            ingredient_labels = tuple(label for _, label in parsed)
            result = str(item["result"])
            notes = str(item.get("notes", ""))
            self.recipes.append(Recipe(ingredients=ingredients, ingredient_labels=ingredient_labels, result=result, notes=notes))

    @staticmethod
    def _key(text: str) -> str:
        return "".join(str(text).lower().split()).replace("·", "").replace("'", "")

    def canonicalize(self, card: str) -> str:
        key = self._key(card)
        if key in self.alias_to_name:
            return self.alias_to_name[key]

        all_keys = list(self.alias_to_name.keys())
        match = difflib.get_close_matches(key, all_keys, n=1, cutoff=0.78)
        if match:
            return self.alias_to_name[match[0]]

        return card.strip()

    def canonicalize_many(self, cards: Iterable[str]) -> List[str]:
        seen: Set[str] = set()
        out: List[str] = []
        for card in cards:
            normalized = self.canonicalize(card)
            if normalized and normalized not in seen:
                out.append(normalized)
                seen.add(normalized)
        return out

    def parse_ingredient_slot(self, slot: Any) -> Tuple[frozenset[str], str]:
        if isinstance(slot, str):
            card = self.canonicalize(slot)
            return frozenset([card]), card

        if isinstance(slot, list):
            cards = self.canonicalize_many(str(card) for card in slot)
            return frozenset(cards), " / ".join(cards)

        if isinstance(slot, dict):
            if "group" in slot:
                group_name = str(slot["group"])
                cards = sorted(self.groups.get(group_name, set()))
                if not cards:
                    raise ValueError(f"Unknown recipe group: {group_name}")
                return frozenset(cards), group_name
            if "any_of" in slot and isinstance(slot["any_of"], list):
                cards = self.canonicalize_many(str(card) for card in slot["any_of"])
                label = str(slot.get("label") or " / ".join(cards))
                return frozenset(cards), label

        raise ValueError(f"Unsupported recipe ingredient slot: {slot!r}")


def format_slot(slot: Set[str], label: str) -> str:
    if len(slot) == 1:
        return next(iter(slot))
    return label


def describe_recipe_match(recipe: Recipe, reward: str, existing: Set[str], reward_slot_index: int) -> str:
    parts: List[str] = []
    for index, slot in enumerate(recipe.ingredients):
        if index == reward_slot_index:
            parts.append(reward)
            continue
        owned = sorted(slot & existing)
        if owned:
            parts.append(owned[0])
        else:
            parts.append(format_slot(set(slot), recipe.ingredient_labels[index]))
    return " + ".join(parts)


def recipe_progress(recipe: Recipe, existing: Set[str]) -> EvolutionProgress:
    owned_parts: List[str] = []
    missing_parts: List[str] = []
    formula_parts: List[str] = []

    for slot, label in zip(recipe.ingredients, recipe.ingredient_labels):
        owned = sorted(slot & existing)
        if owned:
            owned_parts.append(owned[0])
            formula_parts.append(owned[0])
        else:
            missing = format_slot(set(slot), label)
            missing_parts.append(missing)
            formula_parts.append(missing)

    total = max(len(recipe.ingredients), 1)
    ready = not missing_parts
    score = 100 if ready else int((len(owned_parts) / total) * 100)
    return EvolutionProgress(
        result=recipe.result,
        score=score,
        ready=ready,
        owned=owned_parts,
        missing=missing_parts,
        formula=" + ".join(formula_parts),
        notes=recipe.notes,
    )


def evolution_radar(book: RecipeBook, existing_cards: Sequence[str], limit: int = 8) -> List[EvolutionProgress]:
    existing = set(book.canonicalize_many(existing_cards))
    progress = [recipe_progress(recipe, existing) for recipe in book.recipes]
    active = [item for item in progress if item.ready or item.owned]
    if active:
        progress = active
    progress.sort(
        key=lambda item: (
            -int(item.ready),
            -item.score,
            len(item.missing),
            item.result,
        )
    )
    return progress[:limit]


def recommend(book: RecipeBook, existing_cards: Sequence[str], reward_cards: Sequence[str]) -> List[Recommendation]:
    normalized_existing = [book.canonicalize(card) for card in existing_cards if str(card).strip()]
    existing_counts = Counter(normalized_existing)
    existing = set(existing_counts)
    rewards = book.canonicalize_many(reward_cards)
    reward_set = set(rewards)
    radar = evolution_radar(book, normalized_existing, limit=20)
    ready_evolutions = [item for item in radar if item.ready]
    recommendations: List[Recommendation] = []

    for reward in rewards:
        details: List[str] = []
        best_score = 0
        best_title = "暂时没有发现合成收益"

        owned_count = existing_counts.get(reward, 0)
        if owned_count:
            best_score = max(best_score, 10)
            details.append(f"库存已有 {owned_count} 张；如果这张牌可叠加，拿取后将变为 {owned_count + 1} 张。")

        if reward == "进化宝石":
            if ready_evolutions:
                best_score = max(best_score, 110)
                best_title = f"可立刻进化：{ready_evolutions[0].result}"
                for item in ready_evolutions[:3]:
                    details.append(f"{item.formula} => {item.result}")
            else:
                best_score = max(best_score, 15)
                details.append("当前没有已满足材料的进化路线，进化宝石暂时不急。")

        for recipe in book.recipes:
            reward_slot_indexes = [index for index, slot in enumerate(recipe.ingredients) if reward in slot]

            for reward_slot_index in reward_slot_indexes:
                missing_slots: List[str] = []
                other_reward_slots: List[str] = []
                already_have: List[str] = []
                material_counts: List[str] = []

                for index, slot in enumerate(recipe.ingredients):
                    label = format_slot(set(slot), recipe.ingredient_labels[index])
                    matching_counts = [(card, existing_counts.get(card, 0)) for card in sorted(slot)]
                    count_text = " / ".join(f"{card}×{count}" for card, count in matching_counts if count)
                    material_counts.append(f"{label}：{count_text or '0'}")

                    if index == reward_slot_index:
                        continue
                    owned = sorted(slot & existing)
                    if owned:
                        already_have.append(owned[0])
                        continue
                    missing_slots.append(label)
                    if slot & reward_set:
                        other_reward_slots.append(label)

                recipe_text = describe_recipe_match(recipe, reward, existing, reward_slot_index)
                if not missing_slots:
                    best_score = max(best_score, 100)
                    best_title = f"可接上合成线：{recipe.result}"
                    details.append(f"{recipe_text} => {recipe.result}")
                elif other_reward_slots:
                    best_score = max(best_score, 65)
                    details.append(f"{reward} 属于 {recipe.result}，但还差：{'、'.join(missing_slots)}")
                elif already_have:
                    best_score = max(best_score, 50)
                    details.append(f"{reward} 已经有搭子 {'、'.join(already_have)}，还差：{'、'.join(missing_slots)}")
                else:
                    best_score = max(best_score, 20)
                    details.append(f"{reward} 可用于 {recipe.result}，但当前缺：{'、'.join(missing_slots)}")
                details.append(f"{recipe.result} 材料库存：{'；'.join(material_counts)}")

        if not details:
            details.append("合成表里没有找到它和已有卡的直接关系。")

        recommendations.append(Recommendation(card=reward, score=best_score, title=best_title, details=details))

    recommendations.sort(key=lambda item: (-item.score, rewards.index(item.card)))
    return recommendations


def image_to_data_url(path: Path) -> str:
    mime_type = mimetypes.guess_type(path.name)[0] or "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def extract_from_images(
    *,
    recipe_image: Optional[Path],
    existing_image: Optional[Path],
    rewards_image: Optional[Path],
    model: str,
) -> Dict[str, Any]:
    api_key_env = os.environ.get("VAMPIRE_ADVISOR_API_KEY_ENV", "OPENAI_API_KEY")
    api_key = os.environ.get(api_key_env)
    if not api_key:
        raise RuntimeError(f"图片模式需要先设置 {api_key_env}。")

    try:
        from openai import OpenAI
    except ImportError as exc:
        raise RuntimeError("当前 Python 环境没有 openai 包；请先安装 openai，或使用文字参数模式。") from exc

    prompt = """
你是一个游戏卡牌截图识别器。请从图片中提取：
1. existing_cards: “抽牌堆/已有卡牌”截图里所有卡牌名称。
2. reward_cards: “选择奖励/升级奖励”截图里所有可选奖励卡牌名称。
3. recipes: 如果提供了合成表图片，请提取能读出的合成关系。每项格式为 {"ingredients": ["卡A","卡B"], "result": "结果卡", "notes": "可选说明"}。

只输出 JSON，不要 Markdown。无法确定的名字用最接近的中文卡名，实在无法确定才写 unknown。
JSON 格式：
{
  "existing_cards": [],
  "reward_cards": [],
  "recipes": []
}
""".strip()

    content: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
    for label, path in (
        ("合成表", recipe_image),
        ("抽牌堆/已有卡牌", existing_image),
        ("选择奖励", rewards_image),
    ):
        if path:
            content.append({"type": "text", "text": f"下面这张图是：{label}"})
            content.append({"type": "image_url", "image_url": {"url": image_to_data_url(path), "detail": "high"}})

    client_kwargs: Dict[str, Any] = {"api_key": api_key}
    base_url = os.environ.get("VAMPIRE_ADVISOR_BASE_URL")
    if base_url:
        client_kwargs["base_url"] = base_url
    client = OpenAI(**client_kwargs)
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": content}],
        response_format={"type": "json_object"},
        temperature=0,
    )
    text = response.choices[0].message.content or "{}"
    return json.loads(text)


def merge_vision_recipes(book: RecipeBook, extracted: Dict[str, Any]) -> None:
    for item in extracted.get("recipes", []):
        ingredients = item.get("ingredients") or []
        if not isinstance(ingredients, list) or not ingredients:
            continue
        recipe = Recipe(
            ingredients=tuple(frozenset([card]) for card in book.canonicalize_many(str(card) for card in ingredients)),
            ingredient_labels=tuple(book.canonicalize_many(str(card) for card in ingredients)),
            result=str(item.get("result") or "未知合成结果"),
            notes=str(item.get("notes") or "来自图片识别"),
        )
        if recipe.ingredients not in {old.ingredients for old in book.recipes}:
            book.recipes.append(recipe)


def format_output(existing: Sequence[str], rewards: Sequence[str], recommendations: Sequence[Recommendation]) -> str:
    lines: List[str] = []
    lines.append(f"已有卡：{count_text(existing)}")
    lines.append(f"奖励卡：{count_text(rewards)}")
    lines.append("")

    if not recommendations:
        lines.append("没有可判断的奖励卡。")
        return "\n".join(lines)

    top = recommendations[0]
    lines.append(f"推荐：{top.card}")
    lines.append(f"理由：{top.title}")
    for detail in top.details:
        lines.append(f"- {detail}")

    if len(recommendations) > 1:
        lines.append("")
        lines.append("其他选项：")
        for item in recommendations[1:]:
            lines.append(f"- {item.card}：{item.title}（分数 {item.score}）")
            for detail in item.details[:2]:
                lines.append(f"  {detail}")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="吸血鬼爬行者卡牌合成推荐器")
    parser.add_argument("--recipes", type=Path, default=DEFAULT_RECIPES, help="合成表 JSON 路径")
    parser.add_argument("--existing", help="已有卡牌，逗号分隔")
    parser.add_argument("--rewards", help="本次奖励卡牌，逗号分隔")
    parser.add_argument("--recipe-image", type=Path, help="合成表截图，可选")
    parser.add_argument("--existing-image", type=Path, help="抽牌堆/已有卡牌截图，可选")
    parser.add_argument("--rewards-image", type=Path, help="选择奖励截图，可选")
    parser.add_argument("--model", default=os.environ.get("VAMPIRE_ADVISOR_MODEL", "gpt-4.1-mini"))
    parser.add_argument("--dump-vision-json", action="store_true", help="打印图片识别出的 JSON，便于校对")
    args = parser.parse_args()

    book = RecipeBook(args.recipes)
    existing = split_cards(args.existing)
    rewards = split_cards(args.rewards)

    if args.recipe_image or args.existing_image or args.rewards_image:
        extracted = extract_from_images(
            recipe_image=args.recipe_image,
            existing_image=args.existing_image,
            rewards_image=args.rewards_image,
            model=args.model,
        )
        if args.dump_vision_json:
            print(json.dumps(extracted, ensure_ascii=False, indent=2))
            print()
        merge_vision_recipes(book, extracted)
        if not existing:
            existing = [str(card) for card in extracted.get("existing_cards", [])]
        if not rewards:
            rewards = [str(card) for card in extracted.get("reward_cards", [])]

    normalized_existing = [book.canonicalize(card) for card in existing if str(card).strip()]
    normalized_rewards = book.canonicalize_many(rewards)
    recommendations = recommend(book, normalized_existing, normalized_rewards)
    print(format_output(normalized_existing, normalized_rewards, recommendations))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
