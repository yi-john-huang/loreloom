"""Synthetic vault builders shared by the recall, handoff, and tool tests.

Every value here is invented. No text from a real vault belongs in this file.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from random import Random

# Every command reads which vaults this computer has. No test may read or change the real
# file, so each one starts without a registered vault.
os.environ["LORELOOM_CONFIG_DIR"] = str(Path(__file__).resolve().parent / "no user settings")
os.environ.pop("LORELOOM_VAULT", None)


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


def git(folder: Path, *arguments: str) -> str:
    """Run git with an invented author and without the settings of this computer."""
    environment = {
        name: value for name, value in os.environ.items() if not name.startswith("GIT_")
    } | {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "tests@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "tests@example.invalid",
    }
    return subprocess.run(
        ["git", "-C", str(folder), *arguments],
        check=True, capture_output=True, encoding="utf-8", env=environment,
    ).stdout.strip()


def make_repository(root: Path, origin: str | None = None) -> Path:
    """Create a Git repository without a commit."""
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "--quiet", "--initial-branch=main")
    if origin is not None:
        git(root, "remote", "add", "origin", origin)
    return root


HANDOFF_CONFIG = """[tool.loreloom.handoffs]
enabled = true
auto_push = false
branch = "handoffs"
private_remote = ""
repositories = ["Demo-App", "notes"]

[tool.loreloom.handoffs.bots.demo-bot]
routine = "garden-digest"
interval_hours = 24
"""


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


def make_large_vault(root: Path, count: int = 2000, items: int = 0) -> Path:
    """Create `count` records of about 9 KB: 9 in 10 are Wiki pages. Add small work items.

    The size matches a mature vault. The text is random but repeatable.
    """
    make_vault(root)
    for number in range(items):
        name = f"2026-item-{number:04}"
        write(root, f"Handoffs/work-items/{name}.md", (
            f"---\ntype: work-item\nid: {name}\ntitle: Item {number}\n"
            f"status: {('to-do', 'in-progress')[number % 2]}\nproduct: demo\n"
            f"created: 2026-01-01T09:00:00Z\nupdated: 2026-01-{1 + number % 28:02}T09:00:00Z\n"
            f"---\n\n# Item {number}\n\nA short text about the work.\n"))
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


# Pages about the same subjects as the pages above. None of them answers a
# question in examples/recall-bench.yaml, so each one is a wrong result.
_BENCH_NEIGHBORS = (
    ("entities", "京都車站", "京都的主要車站。",
     "車站裡有很多餐廳和伴手禮店。旅館的接駁車在南側出口。"),
    ("synthesis", "大阪兩日行程", "大阪的路線安排。",
     "第一天逛市場，第二天看城堡。交通用地鐵，住在車站附近的旅館。"),
    ("concepts", "Coffee bean storage", "How to keep coffee beans fresh.",
     "Keep the beans in a closed bag away from light. Old beans taste flat, and "
     "the espresso is thin."),
    ("concepts", "冷萃咖啡", "用冷水慢慢萃取咖啡。",
     "咖啡粉泡冷水十二小時。味道不苦也不酸，適合夏天喝。"),
    ("concepts", "Pizza dough", "A simple dough for pizza at home.",
     "Mix flour, water, salt, and yeast. Let it rest in the fridge for one day. "
     "Sourdough also works, but it needs more time."),
    ("concepts", "麵包保存", "讓麵包保持柔軟的方法。",
     "麵包放涼再裝袋，不要放冰箱。吃不完可以冷凍，酵母麵包放得比較久。"),
    ("concepts", "Obsidian 範本", "用範本建立 Obsidian 筆記。",
     "把範本放在同一個資料夾，再設定快速鍵。外掛可以自動填日期。"),
    ("concepts", "Git rebase", "Moving a branch on top of another branch.",
     "A rebase writes the commits of a branch again. Do not do it on a branch "
     "that other people work on."),
    ("concepts", "午睡", "午睡多久比較好。",
     "午睡不要太久，不然晚上睡不著。睡前也不要喝咖啡。"),
    ("concepts", "Monthly budget", "How to plan the money for each month.",
     "Write down the fixed costs first. Put what is left into savings or use it "
     "for fun."),
    ("sources", "債券入門", "債券和利率的基本概念。",
     "利率上升時債券價格下跌。長期投資可以和基金搭配，分散風險。"),
    ("entities", "草津の温泉街", "湯畑を中心にした温泉の町。",
     "宿がたくさんある。タオルを首にかけて歩く人が多い。"),
    ("concepts", "日本語の助詞", "「は」と「が」の使い分け。",
     "話題には「は」を使い、新しい情報には「が」を使う。"),
    ("concepts", "カメラの手入れ", "レンズとカメラを掃除する方法。",
     "暗い場所にしまわない。写真を撮った後は、柔らかい布でレンズを拭く。"),
    ("sources", "Running shoes", "Notes on when to replace running shoes.",
     "Old shoes can make the knee and the foot hurt. Walk in new shoes before "
     "you run in them."),
    ("synthesis", "蔬菜播種時間", "每個季節適合種的蔬菜。",
     "春天種番茄，秋天種花椰菜和蘿蔔。陽台菜園要選大一點的花盆。"),
    ("concepts", "Pumpkin soup", "A soup for cold evenings.",
     "Roast the pumpkin first. A small pumpkin from the village market is sweet "
     "enough."),
    ("entities", "Rain gauge", "A tool that measures rain in the garden.",
     "Empty it every day and write the rain down. Bring it inside in winter "
     "before the water can freeze and break it."),
    ("concepts", "Dry leaves", "What to do with leaves in the garden.",
     "Collect dry leaves in a bin. They protect the soil from frost."),
    ("entities", "蘆薈", "常見的室內植物。",
     "需要陽光，澆水不要太多。葉子裡的汁液可以擦皮膚。"),
)
_BENCH_HANDOFFS = (
    ("projects/demo", "csv-import", "CSV import skips the last row",
     "Read the file again without the final line break, then add a test."),
    ("projects/demo", "table-style", "Table style is wrong in dark mode",
     "Change the border color of the table, and check the empty state."),
    ("bots/moss", "photo-limit", "Garden digest without photos",
     "The photo service refused the request. Wait one day before the next try."),
    ("bots/moss", "weather-feed", "菜園日報的天氣資料太舊",
     "天氣來源晚了一天才更新。下次先看資料的日期。"),
)

# Everyday sentences for the filler pages. They hold the common words that real
# notes hold, and they touch the subjects of the questions without an answer.
_BENCH_SENTENCES = (
    "I am not sure what to do with this yet, so I will leave it here for now.",
    "It is easy to forget how long this takes when you are in a hurry.",
    "We should ask again before the end of the month, because the date can change.",
    "What worked last time was to start early and to take a break in between.",
    "There is still some work left on this, but it can wait until next week.",
    "The water was cold, and the road along the river was closed again.",
    "Did I pay for the tickets, or do I have to do that on the day itself?",
    "My knee was fine after the walk, but the shoes are too small.",
    "She said that the money comes back when you return the bottle.",
    "How often does the bus run on Sunday, and where does it stop?",
    "Keep the receipt in the blue box on the shelf next to the door.",
    "The branch of the old tree broke in the wind, and it fell on the path.",
    "I should try the other bakery, since this bread was dry on the first day.",
    "They moved the table to the window so that the plant gets more light.",
    "Which one is better depends on how much time you have in the morning.",
    "The list is empty at the moment, and nobody knows who is going to fill it.",
    "今天沒有什麼特別的事，晚上早一點睡。",
    "這件事要再想一下，下次決定要不要做。",
    "上次去的時候人很多，這次想要早一點出門。",
    "為什麼會這樣？可能是因為太久沒有整理了。",
    "價格比去年高一點，但是還可以接受。",
    "早上喝了一杯咖啡，然後去市場買蔬菜。",
    "旅館的房間很安靜，不過離車站有一點遠。",
    "要不要換一個新的，等下個月再決定。",
    "手機的螢幕有一點暗，設定調整之後好多了。",
    "天氣太熱，植物的葉子都垂下來了。",
    "今日は少し寒いので、家で本を読む。",
    "駅から歩いて行くのは大変だから、バスを使う。",
    "写真を撮るのを忘れたので、また行きたい。",
    "いつ終わるかまだ分からない。",
    "友だちと温泉の話をした。",
    "新しいノートを買ったが、まだ使っていない。",
)


def _write_bench_filler(root: Path, count: int) -> None:
    """Write everyday notes. Most are short, and some are long, as in real vaults."""
    random = Random(count)
    sections = ("sources", "entities", "concepts", "synthesis")
    for number in range(count):
        size = random.choice((4, 6, 8, 12, 30))
        text = "\n\n".join(random.choices(_BENCH_SENTENCES, k=size)) + "\n"
        section = sections[number % 4]
        write(
            root,
            f"Wiki/{section}/Note {number}.md",
            wiki_page(
                f"Note {number}", text, section=section,
                summary=random.choice(_BENCH_SENTENCES).replace(":", ""),
                updated=f"2026-{1 + number % 12:02}-{1 + number % 28:02}",
            ),
        )


def make_bench_vault(root: Path) -> Path:
    """Create the vault that examples/recall-bench.yaml asks about."""
    make_vault(root)
    _write_bench_filler(root, 200)
    for section, title, summary, body in _BENCH_PAGES + _BENCH_NEIGHBORS:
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
    for folder, name, title, action in _BENCH_HANDOFFS:
        kind = "run" if folder.startswith("bots/") else "session"
        write(
            root,
            f"Handoffs/{folder}/{name}.md",
            handoff(title, kind=kind, owner=folder.partition("/")[2],
                    body=f"## Next action\n\n{action}\n"),
        )
    return root


def commits(folder: Path, place: str = "HEAD") -> list[str]:
    """Return each commit, without the empty commits of the tool, which stay local."""
    listed = git(folder, "log", "--format=%T %an %s", place).splitlines()
    return [commit for commit in listed if "Refuse a commit that started" not in commit]
