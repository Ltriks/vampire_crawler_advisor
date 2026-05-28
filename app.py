#!/usr/bin/env python3
"""Local web app for paste-to-recommend card choices."""

from __future__ import annotations

import base64
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from advisor import DEFAULT_RECIPES, RecipeBook, evolution_radar, format_output, recommend
from env_loader import load_dotenv


HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")

INDEX_HTML = HERE / "static" / "index.html"
STATE_PATH = HERE / "state.json"
SAVE_DIR = HERE / "game_saves"
MODEL = os.environ.get("VAMPIRE_ADVISOR_MODEL", "gpt-4.1-mini")
BASE_URL = os.environ.get("VAMPIRE_ADVISOR_BASE_URL")
API_KEY_ENV = os.environ.get("VAMPIRE_ADVISOR_API_KEY_ENV", "OPENAI_API_KEY")

app = FastAPI(title="Vampire Crawler Advisor")


class RecognizeRequest(BaseModel):
    image: str
    kind: str


class CardsRequest(BaseModel):
    cards: List[str]
    mode: str = "merge"


class RecommendRequest(BaseModel):
    rewards: List[str]


class ChooseRequest(BaseModel):
    card: str
    rewards: List[str] = []


class RemoveRequest(BaseModel):
    card: str


class EvolveRequest(BaseModel):
    result: str


def now_text() -> str:
    return datetime.now().isoformat(timespec="seconds")


def empty_state() -> Dict[str, Any]:
    now = now_text()
    return {"owned": [], "history": [], "undo_stack": [], "created_at": now, "updated_at": now}


def load_state() -> Dict[str, Any]:
    if not STATE_PATH.exists():
        return empty_state()
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def save_state(state: Dict[str, Any]) -> None:
    state.setdefault("owned", [])
    state.setdefault("history", [])
    state.setdefault("undo_stack", [])
    state.setdefault("created_at", now_text())
    state["updated_at"] = now_text()
    tmp_path = STATE_PATH.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(STATE_PATH)


def archive_state(state: Dict[str, Any], reason: str) -> str | None:
    if not state.get("owned") and not state.get("history"):
        return None

    SAVE_DIR.mkdir(exist_ok=True)
    archived = dict(state)
    archived["archived_at"] = now_text()
    archived["archive_reason"] = reason
    filename = f"game-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    path = SAVE_DIR / filename
    path.write_text(json.dumps(archived, ensure_ascii=False, indent=2), encoding="utf-8")
    return filename


def state_snapshot(state: Dict[str, Any], label: str) -> Dict[str, Any]:
    return {
        "label": label,
        "at": now_text(),
        "owned": list(state.get("owned", [])),
        "history": list(state.get("history", [])),
        "created_at": state.get("created_at") or now_text(),
        "updated_at": state.get("updated_at") or now_text(),
    }


def push_undo(state: Dict[str, Any], label: str) -> None:
    stack = list(state.get("undo_stack", []))
    stack.append(state_snapshot(state, label))
    state["undo_stack"] = stack[-20:]


def book() -> RecipeBook:
    return RecipeBook(DEFAULT_RECIPES)


def recipe_data() -> Dict[str, Any]:
    return json.loads(DEFAULT_RECIPES.read_text(encoding="utf-8"))


def card_library_payload() -> List[Dict[str, Any]]:
    data = recipe_data()
    aliases_by_name: Dict[str, List[str]] = {
        str(name): [str(alias) for alias in aliases]
        for name, aliases in data.get("aliases", {}).items()
        if isinstance(aliases, list)
    }
    names = set(aliases_by_name)
    material_names: set[str] = set()
    evolution_names: set[str] = set()

    for members in data.get("groups", {}).values():
        if isinstance(members, list):
            names.update(str(member) for member in members)
            material_names.update(str(member) for member in members)

    for recipe in data.get("recipes", []):
        result = str(recipe.get("result", "")).strip()
        if result:
            names.add(result)
            evolution_names.add(result)
        for ingredient in recipe.get("ingredients", []):
            if isinstance(ingredient, str):
                names.add(ingredient)
                material_names.add(ingredient)
            elif isinstance(ingredient, list):
                names.update(str(item) for item in ingredient)
                material_names.update(str(item) for item in ingredient)
            elif isinstance(ingredient, dict) and isinstance(ingredient.get("any_of"), list):
                names.update(str(item) for item in ingredient["any_of"])
                material_names.update(str(item) for item in ingredient["any_of"])

    cards: List[Dict[str, Any]] = []
    for name in sorted(names):
        aliases = aliases_by_name.get(name, [])
        if name in evolution_names:
            kind = "进化"
        elif name == "进化宝石":
            kind = "宝石"
        elif name in material_names:
            kind = "材料"
        else:
            kind = "卡牌"
        cards.append({"name": name, "aliases": aliases, "kind": kind})
    return cards


def normalize_card_list(recipe_book: RecipeBook, cards: List[str]) -> List[str]:
    return [recipe_book.canonicalize(card) for card in cards if str(card).strip()]


def unique_cards(cards: List[str]) -> List[str]:
    return book().canonicalize_many(cards)


def radar_payload(recipe_book: RecipeBook, owned: List[str]) -> List[Dict[str, Any]]:
    return [
        {
            "result": item.result,
            "score": item.score,
            "ready": item.ready,
            "owned": item.owned,
            "missing": item.missing,
            "formula": item.formula,
            "notes": item.notes,
        }
        for item in evolution_radar(recipe_book, owned, limit=10)
    ]


def consume_evolution(recipe_book: RecipeBook, owned_cards: List[str], result: str) -> tuple[List[str], List[str]]:
    owned = normalize_card_list(recipe_book, owned_cards)
    owned_set = set(owned)

    recipe = next((item for item in recipe_book.recipes if item.result == result), None)
    if not recipe:
        raise HTTPException(status_code=404, detail=f"没有找到进化结果：{result}")

    consumed: List[str] = []
    for slot in recipe.ingredients:
        matches = [card for card in owned if card in slot]
        if not matches:
            label = next(iter(slot)) if len(slot) == 1 else " / ".join(sorted(slot))
            raise HTTPException(status_code=400, detail=f"还缺少材料：{label}")
        consumed.append(matches[0])

    updated = list(owned)
    for card in consumed:
        updated.remove(card)
    updated.append(result)
    return updated, consumed


def state_payload(state: Dict[str, Any]) -> Dict[str, Any]:
    recipe_book = book()
    owned = normalize_card_list(recipe_book, state.get("owned", []))
    state["owned"] = owned
    state.setdefault("history", [])
    state.setdefault("undo_stack", [])
    state.setdefault("created_at", now_text())
    state.setdefault("updated_at", now_text())
    state["radar"] = radar_payload(recipe_book, owned)
    state["undo_available"] = bool(state["undo_stack"])
    state["undo_count"] = len(state["undo_stack"])
    return state


def summarize(rewards: List[str]) -> Dict[str, Any]:
    state = load_state()
    recipe_book = book()
    owned = normalize_card_list(recipe_book, state.get("owned", []))
    normalized_rewards = recipe_book.canonicalize_many(rewards)
    recs = recommend(recipe_book, owned, normalized_rewards)
    return {
        "owned": owned,
        "rewards": normalized_rewards,
        "recommendations": [
            {"card": item.card, "score": item.score, "title": item.title, "details": item.details}
            for item in recs
        ],
        "radar": radar_payload(recipe_book, owned),
        "created_at": state.get("created_at"),
        "updated_at": state.get("updated_at"),
        "text": format_output(owned, normalized_rewards, recs),
    }


def data_url_payload(data_url: str) -> str:
    if not data_url.startswith("data:image/"):
        raise HTTPException(status_code=400, detail="需要图片数据。")
    try:
        header, payload = data_url.split(",", 1)
        base64.b64decode(payload, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="图片数据格式不正确。") from exc
    return data_url


def recognize_cards(image: str, kind: str) -> List[str]:
    api_key = os.environ.get(API_KEY_ENV)
    if not api_key:
        raise HTTPException(status_code=400, detail=f"图片识别需要先设置 {API_KEY_ENV}。")

    try:
        from openai import OpenAI
    except ImportError as exc:
        raise HTTPException(status_code=500, detail="当前环境没有 openai 包。") from exc

    labels = {
        "rewards": "升级奖励截图。只提取可以选择的奖励卡牌名称，不要提取左侧大图属性说明。如果奖励里是宝石，按具体类型输出，例如进化宝石。",
        "deck": "抽牌堆/已有卡牌截图。逐张提取所有已有卡牌名称。重复卡牌必须重复输出，例如同一张卡出现3次，就在 cards 里写3次。",
    }
    if kind not in labels:
        raise HTTPException(status_code=400, detail="kind 必须是 rewards 或 deck。")

    prompt = f"""
你是游戏截图识别器。图片类型：{labels[kind]}
请输出 JSON，格式严格为 {{"cards":["卡名1","卡名2"]}}。
要求：
- 只输出卡牌名称。
- 如果图片类型是抽牌堆/已有卡牌，必须保留重复卡牌，不要合并计数。
- 优先使用中文名。
- 不能确定时给最接近的卡牌名，不要输出解释。
""".strip()

    client_kwargs: Dict[str, Any] = {"api_key": api_key}
    if BASE_URL:
        client_kwargs["base_url"] = BASE_URL
    client = OpenAI(**client_kwargs)
    try:
        response = client.chat.completions.create(
            model=MODEL,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": data_url_payload(image), "detail": "high"}},
                    ],
                }
            ],
            response_format={"type": "json_object"},
            temperature=0,
        )
        parsed = json.loads(response.choices[0].message.content or "{}")
    except Exception as exc:
        message = str(exc)
        if "Incorrect API key" in message or "invalid_api_key" in message:
            message = "OpenAI API key 无效。请撤销刚才泄露的 key，创建新 key 后重新启动服务。"
        elif "401" in message or "Unauthorized" in message:
            message = "OpenAI API key 没有通过认证。请检查 OPENAI_API_KEY 是否设置为新 key。"
        elif "model" in message.lower():
            message = f"视觉模型调用失败：{message}。请确认 VAMPIRE_ADVISOR_MODEL 是视觉理解模型，例如 qwen-vl-plus 或 qwen3-vl-plus。"
        else:
            message = f"图片识别失败：{message}"
        raise HTTPException(status_code=500, detail=message) from exc

    cards = parsed.get("cards", [])
    if not isinstance(cards, list):
        return []
    valid_cards = [str(card) for card in cards if str(card).strip() and str(card).strip() != "unknown"]
    if kind == "deck":
        return normalize_card_list(book(), valid_cards)
    return unique_cards(valid_cards)


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return INDEX_HTML.read_text(encoding="utf-8")


@app.get("/api/state")
def get_state() -> Dict[str, Any]:
    state = load_state()
    payload = state_payload(state)
    save_state({
        "owned": payload["owned"],
        "history": payload["history"],
        "created_at": payload.get("created_at"),
        "undo_stack": payload.get("undo_stack", []),
    })
    payload = state_payload(load_state())
    return payload


@app.get("/api/cards")
def cards() -> Dict[str, Any]:
    return {"cards": card_library_payload()}


@app.post("/api/recognize")
def recognize(req: RecognizeRequest) -> Dict[str, Any]:
    cards = recognize_cards(req.image, req.kind)
    result: Dict[str, Any] = {"cards": cards}
    if req.kind == "rewards":
        result["recommendation"] = summarize(cards)
    return result


@app.post("/api/recommend")
def api_recommend(req: RecommendRequest) -> Dict[str, Any]:
    return summarize(req.rewards)


@app.post("/api/deck")
def update_deck(req: CardsRequest) -> Dict[str, Any]:
    state = load_state()
    recipe_book = book()
    incoming = normalize_card_list(recipe_book, req.cards)
    push_undo(state, "替换卡库" if req.mode == "replace" else "加入卡库")
    if req.mode == "replace":
        state["owned"] = incoming
    else:
        state["owned"] = normalize_card_list(recipe_book, list(state.get("owned", [])) + incoming)
    save_state(state)
    return state_payload(state)


@app.post("/api/choose")
def choose(req: ChooseRequest) -> Dict[str, Any]:
    state = load_state()
    recipe_book = book()
    chosen = normalize_card_list(recipe_book, [req.card])
    if not chosen:
        raise HTTPException(status_code=400, detail="没有有效卡牌。")
    push_undo(state, f"选择 {chosen[0]}")
    if chosen[0] != "进化宝石":
        state["owned"] = normalize_card_list(recipe_book, list(state.get("owned", [])) + chosen)
    else:
        state["owned"] = normalize_card_list(recipe_book, list(state.get("owned", [])))
    state.setdefault("history", []).insert(
        0,
        {
            "at": datetime.now().isoformat(timespec="seconds"),
            "chosen": chosen[0],
            "rewards": unique_cards(req.rewards),
        },
    )
    state["history"] = state["history"][:50]
    save_state(state)
    return state_payload(state)


@app.post("/api/remove")
def remove(req: RemoveRequest) -> Dict[str, Any]:
    state = load_state()
    recipe_book = book()
    target = normalize_card_list(recipe_book, [req.card])
    if target:
        owned = normalize_card_list(recipe_book, state.get("owned", []))
        try:
            push_undo(state, f"移除 {target[0]}")
            owned.remove(target[0])
        except ValueError:
            pass
        state["owned"] = owned
    save_state(state)
    return state_payload(state)


@app.post("/api/evolve")
def evolve(req: EvolveRequest) -> Dict[str, Any]:
    state = load_state()
    recipe_book = book()
    result = recipe_book.canonicalize(req.result)
    push_undo(state, f"进化 {result}")
    updated, consumed = consume_evolution(recipe_book, state.get("owned", []), result)
    state["owned"] = updated
    state.setdefault("history", []).insert(
        0,
        {
            "at": datetime.now().isoformat(timespec="seconds"),
            "chosen": f"进化：{result}",
            "rewards": consumed,
        },
    )
    state["history"] = state["history"][:50]
    save_state(state)
    return state_payload(state)


@app.post("/api/reset")
def reset() -> Dict[str, Any]:
    old_state = load_state()
    archive_state(old_state, "reset")
    undo_stack = list(old_state.get("undo_stack", []))
    undo_stack.append(state_snapshot(old_state, "清空"))
    state = empty_state()
    state["undo_stack"] = undo_stack[-20:]
    save_state(state)
    return state_payload(state)


@app.post("/api/new-game")
def new_game() -> Dict[str, Any]:
    old_state = load_state()
    archived = archive_state(old_state, "new_game")
    undo_stack = list(old_state.get("undo_stack", []))
    undo_stack.append(state_snapshot(old_state, "新开游戏"))
    state = empty_state()
    state["undo_stack"] = undo_stack[-20:]
    save_state(state)
    payload = state_payload(state)
    payload["archived"] = archived
    return payload


@app.post("/api/undo")
def undo() -> Dict[str, Any]:
    state = load_state()
    stack = list(state.get("undo_stack", []))
    if not stack:
        raise HTTPException(status_code=400, detail="没有可撤销的操作。")

    snapshot = stack.pop()
    restored = {
        "owned": list(snapshot.get("owned", [])),
        "history": list(snapshot.get("history", [])),
        "created_at": snapshot.get("created_at") or now_text(),
        "undo_stack": stack,
    }
    save_state(restored)
    payload = state_payload(restored)
    payload["undone"] = snapshot.get("label") or "上一步"
    return payload


@app.exception_handler(HTTPException)
def http_error(_, exc: HTTPException) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"error": exc.detail})


@app.exception_handler(Exception)
def unexpected_error(_, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"error": f"服务内部错误：{exc}"})
