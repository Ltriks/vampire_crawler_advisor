# 吸血鬼爬行者卡牌推荐器

这个小工具用来回答一个问题：本次升级奖励里，哪张卡最值得拿，能和我已有卡牌接上合成线？

## 快速启动

```bash
cd /Users/mcq/Documents/MyVault/vampire_crawler_advisor
python3 -B -m uvicorn app:app --host 127.0.0.1 --port 8765
```

然后打开：

```text
http://127.0.0.1:8765
```

如果要使用截图识别功能，先确认 `.env` 里已经配置好 `DASHSCOPE_API_KEY`。只做文字推荐或手动维护卡库时，可以先不配置视觉模型 key。

## 推荐体验：本地网页

先配置 `.env`：

```bash
cd /Users/mcq/Documents/MyVault/vampire_crawler_advisor
open .env
```

把 `DASHSCOPE_API_KEY=` 后面填成你的 DashScope key。默认配置已经是千问视觉模型：

```env
DASHSCOPE_API_KEY=你的 DashScope key
VAMPIRE_ADVISOR_API_KEY_ENV=DASHSCOPE_API_KEY
VAMPIRE_ADVISOR_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
VAMPIRE_ADVISOR_MODEL=qwen-vl-plus
```

如果你的 DashScope key 是国际站/新加坡区域，把 `VAMPIRE_ADVISOR_BASE_URL` 改成：

```text
https://dashscope-intl.aliyuncs.com/compatible-mode/v1
```

这个工具要用视觉理解模型，不要选 `wanx`、`qwen-image-edit-plus` 这类生图/修图模型。优先试 `qwen-vl-plus`；如果你账号里有 `qwen3-vl-plus`，也可以把 `VAMPIRE_ADVISOR_MODEL` 改成它。

启动：

```bash
cd /Users/mcq/Documents/MyVault/vampire_crawler_advisor
python3 -m uvicorn app:app --host 127.0.0.1 --port 8765
```

打开：

```text
http://127.0.0.1:8765
```

流程：

1. 第一次用 `卡库校准` 粘贴抽牌堆截图，识别后加入或替换卡库。
2. 后续升级时停在 `奖励截图`，直接粘贴选择奖励截图。
3. 页面给出推荐后，点 `我选了这张`。
4. 被选择的卡会自动加入已有卡库，下一轮继续粘贴奖励截图即可。
5. 右侧 `缺卡雷达` 会根据已有卡库显示最接近的进化路线。
6. 同名卡可以重复加入，卡库会显示 `×数量`；`+` 增加一张，`−` 移除一张。
7. 当某条路线满足进化条件时，缺卡雷达会出现 `完成进化`；点击后会消耗材料各一张，并把进化结果加入卡库。
8. 奖励里出现 `进化宝石` 时，如果已有可进化路线，它会优先推荐；选择宝石不会加入卡库，完成进化仍然点右侧 `完成进化`。
9. 当前局会自动暂存到 `state.json`，刷新页面会恢复；点 `新开游戏` 会先把上一局归档到 `game_saves/`，再清空当前卡池。
10. 左侧 `卡牌库` 可以搜索卡名或别名，点 `+` 直接加入当前卡库。
11. 点 `撤销上一步` 可以回退最近一次卡库变更，包括加入、替换、移除、选择、完成进化和新开游戏。

卡库会保存到 `state.json`。
上一局归档会保存到 `game_saves/`。

## 百科导入和校验

从 Steam 百科抓取“进化牌一览”，生成结构化缓存并校验本地合成表：

```bash
cd /Users/mcq/Documents/MyVault/vampire_crawler_advisor
python3 import_steam_guide.py --check
```

输出文件是 `steam_evolutions.json`。如果百科更新导致本地表缺失或不一致，脚本会在 `missing_results` 或 `mismatches` 里列出来。

## 直接用文字跑

```bash
python3 advisor.py --existing "咒缚盒,菠菜,火焰魔杖" --rewards "双鸾宝镯,大蒜,国王圣经"
```

本轮示例会推荐 `国王圣经`，因为它能和已有的 `咒缚盒` 合成。

## 用截图跑

截图模式会读取 `.env`，程序会让视觉模型读取图片里的卡名和合成表：

```bash
python3 advisor.py \
  --recipe-image 合成表.png \
  --existing-image 抽牌堆.png \
  --rewards-image 选择奖励.png \
  --dump-vision-json
```

`--dump-vision-json` 会把识别结果打印出来，方便你发现卡名误读后补到 `recipes.json` 的 `aliases` 里。

## 文件说明

- `advisor.py`：主程序。
- `app.py`：本地网页服务。
- `import_steam_guide.py`：Steam 百科进化表导入和校验脚本。
- `recipes.json`：合成表和卡名别名。后面如果游戏更新新合成，只改这里就行。
- `steam_evolutions.json`：从百科导入的进化组合缓存。

## 校正识别结果

有两类校正：

1. 同一张卡被识别成另一个名字：改 `recipes.json` 里的 `aliases`。例如正确名是 `麻雀小八`，但模型读成 `八麻雀`，就写成：

```json
"麻雀小八": ["八麻雀", "Eight The Sparrow", "eight the sparrow"]
```

2. 图标被视觉模型看成另一张真实卡：先在页面文本框里手动改识别结果，再点推荐或加入卡库。例如 `图菲罗街市` 被看成 `符文追踪器`，不要把 `符文追踪器` 全局加成 `图菲罗街市` 的别名，否则真正的符文追踪器会被改错。

## 进阶组和动态合成

如果多张进阶卡都能占用同一个合成材料位，不要复制多条配方，使用 `groups`：

```json
"groups": {
  "法力之书系": ["轻薄之书", "厚重之书"],
  "魔杖系": ["强能魔杖"]
}
```

配方里引用组：

```json
{
  "ingredients": ["强能魔杖", {"group": "法力之书系"}],
  "result": "神授魔杖",
  "notes": "强能魔杖 + 法力之书系。"
}
```

以后如果发现魔杖的新升级态也能参与这条合成，只要把它加进 `魔杖系`；如果发现新的书类进阶，就加进 `法力之书系`。
