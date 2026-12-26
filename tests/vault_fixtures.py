"""Synthetic vault builders shared by the recall, handoff, and tool tests.

Every value here is invented. No text from a real vault belongs in this file.
"""

from __future__ import annotations

from pathlib import Path
from random import Random


def write(root: Path, relative_path: str, content: str) -> Path:
    path = root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def vault_config(extra: str = "") -> str:
    return (
        '[project]\nname = "demo-vault"\nversion = "0.0.0"\n\n'
        "[tool.loreloom]\n"
        'validation_mode = "daily"\n\n'
        f"{extra}"
    )


def make_vault(root: Path, extra_config: str = "") -> Path:
    """Create the smallest folder that counts as a vault."""
    root.mkdir(parents=True, exist_ok=True)
    write(root, "pyproject.toml", vault_config(extra_config))
    for section in ("sources", "entities", "concepts", "synthesis"):
        (root / "Wiki" / section).mkdir(parents=True, exist_ok=True)
    return root


def wiki_page(
    title: str,
    body: str = "Body text.\n",
    *,
    section: str = "concepts",
    summary: str | None = None,
    status: str = "draft",
    confidence: str = "medium",
    updated: str = "2026-10-11",
    extra: str = "",
) -> str:
    page_type = {
        "sources": "source",
        "entities": "entity",
        "concepts": "concept",
        "synthesis": "synthesis",
    }[section]
    summary_line = f"summary: {summary}\n" if summary is not None else ""
    return (
        f"---\ntitle: {title}\ntype: {page_type}\nstatus: {status}\n"
        f"confidence: {confidence}\nsources:\n  - \"[[Sources/Raw clip]]\"\n"
        f"updated: {updated}\n{summary_line}{extra}---\n\n# {title}\n\n{body}"
    )


def handoff(
    title: str,
    *,
    kind: str = "session",
    owner: str = "demo",
    status: str = "open",
    created: str = "2026-12-01T10:00:00Z",
    agent: str = "claude-code",
    body: str = "## Goal\n\nSynthetic goal.\n",
    extra: str = "",
) -> str:
    """Render a handoff; owner is the project (session) or the bot (run)."""
    if kind == "session":
        fields = (
            f"project: {owner}\nrepository: {owner}\nbranch: main\n"
            "commit: 0123abc\ndirty: false\n"
        )
    else:
        fields = (
            f"bot: {owner}\nrun_id: run-1\nroutine: nightly\nvault_commit: 0123abc\n"
        )
    return (
        f"---\ntype: handoff\nkind: {kind}\ntitle: {title}\nagent: {agent}\n"
        f"status: {status}\ncreated: {created}\nupdated: {created}\n"
        f"{fields}{extra}---\n\n# {title}\n\n{body}"
    )


_ENGLISH = (
    "garden kitchen travel budget camera ticket morning recipe window station "
    "museum weather coffee battery notebook market bridge island planner winter"
).split()
_CHINESE = (
    "今天整理行程", "車站附近的市場", "早上喝咖啡", "預算比上次少", "天氣很好",
    "公園裡散步", "把相機充電", "博物館休館", "搭船去小島", "準備冬天的衣服",
)
_JAPANESE = (
    "朝の市場", "駅から歩く", "カメラを持つ", "温泉に入る", "コーヒーを飲む",
    "橋を渡る", "天気がいい", "切符を買う", "ノートに書く", "冬の準備",
)


def make_large_vault(root: Path, count: int = 2000) -> Path:
    """Create `count` records of about 9 KB: 9 in 10 are Wiki pages.

    The size matches a mature vault. The text is random but repeatable.
    """
    make_vault(root)
    random = Random(count)
    sections = ("sources", "entities", "concepts", "synthesis")
    for number in range(count):
        paragraphs = []
        for _ in range(18):
            words = random.choices(_ENGLISH, k=24)
            words += random.choices(_CHINESE + _JAPANESE, k=16)
            words += [f"item{random.randrange(5000)}" for _ in range(3)]
            random.shuffle(words)
            paragraphs.append(" ".join(words))
        body = "\n\n".join(paragraphs) + "\n"
        month, day = 1 + number % 12, 1 + number % 28
        if number % 10:
            section = sections[number % 4]
            write(
                root,
                f"Wiki/{section}/Page {number}.md",
                wiki_page(
                    f"Page {number} {random.choice(_ENGLISH)}",
                    body,
                    section=section,
                    summary=random.choice(_CHINESE),
                    updated=f"2026-{month:02}-{day:02}",
                ),
            )
        else:
            kind = "session" if number % 20 else "run"
            folder = "projects" if kind == "session" else "bots"
            write(
                root,
                f"Handoffs/{folder}/demo/h{number}.md",
                handoff(
                    f"Handoff {number}",
                    kind=kind,
                    created=f"2026-{month:02}-{day:02}T10:00:00Z",
                    body=body,
                ),
            )
    return root


# Pages for examples/recall-bench.yaml: (section, title, summary, body).
# Neighbors share words on purpose, so a question must find the right one.
_BENCH_PAGES = (
    ("entities", "山行旅館", "京都車站旁的小旅館。",
     "房間不大，早餐有烤魚。老闆推薦步行到錦市場。退房時間可以延後。"),
    ("synthesis", "京都三日行程", "第一次去京都的路線安排。",
     "第一天看寺院，第二天去嵐山，第三天逛市場。交通以公車為主。"),
    ("concepts", "手沖咖啡水溫", "水溫如何影響手沖咖啡的味道。",
     "淺焙豆用比較熱的水，深焙豆用比較低的水溫。太熱會苦，太低會酸。"),
    ("concepts", "Espresso grind size", "How grind size changes an espresso shot.",
     "A finer grind slows the shot. A coarse grind makes it sour and thin."),
    ("concepts", "Sourdough starter care", "Feeding and storing a sourdough starter.",
     "Feed the starter with equal flour and water. Keep it in the fridge when "
     "you do not bake. A grey liquid on top means that it is hungry."),
    ("concepts", "麵包發酵失敗的原因", "麵團不膨脹時要檢查什麼。",
     "常見原因是酵母過期、室溫太低，或鹽直接碰到酵母。"),
    ("concepts", "Obsidian 外掛同步", "在多台裝置之間同步 Obsidian 外掛設定。",
     "把設定資料夾放進 Git，但不要同步 workspace 檔案，否則會衝突。"),
    ("concepts", "Git worktree", "Working on two branches at the same time.",
     "A worktree is a second checkout of one repository. Remove it after the "
     "branch is merged."),
    ("concepts", "睡眠與光線", "晚上的光線會影響入睡。",
     "睡前避免強光和螢幕。早上曬太陽可以讓生理時鐘穩定。"),
    ("concepts", "Emergency fund", "Why to keep cash for unexpected costs.",
     "Keep the money in a savings account, not in stocks. Refill it first after "
     "you use it."),
    ("sources", "指數型基金入門", "長期定期定額投資的基本概念。",
     "分散風險，費用低。不要因為短期下跌就停止扣款。"),
    ("entities", "箱根の温泉宿", "露天風呂がある静かな宿。",
     "夕食は部屋で食べる。駅から送迎バスが出る。タオルは持って行かなくてもいい。"),
    ("concepts", "日本語の敬語", "尊敬語と謙譲語の使い分け。",
     "相手の動作には尊敬語を使い、自分の動作には謙譲語を使う。"),
    ("concepts", "カメラの露出", "絞りとシャッター速度の関係。",
     "暗い場所では絞りを開く。動く人を撮る時はシャッター速度を上げる。"),
    ("sources", "Knee pain and running", "Notes on returning to running after knee pain.",
     "Shorten the stride and rest between runs. Strength work for the hips helps "
     "the knee."),
    ("synthesis", "陽台菜園放棄清單", "試過之後決定不再種的蔬菜。",
     "不再種花椰菜和玉米，因為花盆太淺。之後不要再列入播種建議。"),
    ("synthesis", "Pumpkin contest decision", "Whether to enter the village pumpkin contest.",
     "Skip it this year. The largest pumpkin is too small and the entry fee is high."),
    ("concepts", "Compost smells", "Why a compost bin starts to smell.",
     "Too much wet kitchen waste keeps the air out. Mix in dry leaves and turn it."),
    ("entities", "虎尾蘭", "耐旱的室內植物。",
     "土完全乾了再澆水，冬天一個月一次就夠。"),
)

# Daily pages of an invented bot. They repeat the same words every day, so they
# compete with the one page that answers a question.
_BENCH_DAILY = "Checked tomato, pumpkin, and snail notes. 陽台菜園：番茄澆水、蔬菜播種建議、蝸牛檢查。"
_BENCH_DAILY_EVENTS = {
    4: "The rain barrel cracked and lost its water.",
    9: "蝸牛吃掉了所有的羅勒幼苗。",
}


def make_bench_vault(root: Path) -> Path:
    """Create the vault that examples/recall-bench.yaml asks about."""
    make_large_vault(root, 200)
    for section, title, summary, body in _BENCH_PAGES:
        write(
            root,
            f"Wiki/{section}/{title}.md",
            wiki_page(title, body + "\n", section=section, summary=summary),
        )
    write(
        root,
        "Handoffs/projects/demo/parser.md",
        handoff(
            "Parser rejects empty tables",
            body="## Next action\n\nAdd a test for a table with no rows.\n",
        ),
    )
    write(
        root,
        "Handoffs/projects/demo/csv-export.md",
        handoff(
            "CSV export writes the wrong date order",
            body="## Next action\n\nWrite the year first, then run the export again.\n",
        ),
    )
    for day in range(1, 15):
        event = _BENCH_DAILY_EVENTS.get(day, "Nothing new today.")
        write(
            root,
            f"Wiki/sources/Garden digest 2026-04-{day:02}.md",
            wiki_page(
                f"Garden digest 2026-04-{day:02}",
                f"{_BENCH_DAILY}\n\n{event}\n",
                section="sources",
                summary="Daily garden notes. 每日菜園筆記。",
                updated=f"2026-04-{day:02}",
            ),
        )
    for name, title, action in (
        ("frost-feed", "Garden digest without frost warnings",
         "The frost feed timed out twice. Try the backup feed first."),
        ("seed-prices", "菜園日報缺少種子價格",
         "種子店的網頁改版，價格抓不到。下次先更新網頁位址。"),
    ):
        write(
            root,
            f"Handoffs/bots/moss/{name}.md",
            handoff(title, kind="run", owner="moss", agent="moss",
                    body=f"## Next action\n\n{action}\n"),
        )
    return root
