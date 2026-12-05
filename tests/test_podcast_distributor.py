import subprocess
import xml.etree.ElementTree as ET

import podcast_distributor as pd_module


def sample_strategy_result(best_name="god_system"):
    return {
        "strategy": "fallback",
        "expected_return": 1.23,
        "signals": {"position": "NEUTRAL"},
        "best": {
            "name": best_name,
            "expected_return": 2.5,
            "signals": {"position": "LONG"},
        },
        "strategies": {
            "god_system": {"expected_return": 2.5, "signals": {"position": "LONG"}},
            "bigline": {"expected_return": 1.1, "signals": {"position": "SHORT"}},
        },
    }


def test_summarize_symbol_strategy_surfaces_best_and_details():
    summary = pd_module.summarize_symbol_strategy("QQQ", sample_strategy_result("bigline"))
    assert summary["symbol"] == "QQQ"
    assert summary["best_name"] == "bigline"
    assert summary["best_position"] == "LONG"
    assert summary["best_return"] == 2.5
    # Detail should list both strategies
    assert "bigline SHORT 1.10%" in summary["detail"]
    assert "god_system LONG 2.50%" in summary["detail"]


def test_build_strategy_digest_formats_multiline_overview():
    digest = pd_module.build_strategy_digest(
        {"QQQ": sample_strategy_result("god_system"), "SPY": sample_strategy_result("bigline")}
    )
    assert "QQQ 最佳 god_system（LONG，2.50%）" in digest
    assert "SPY 最佳 bigline（LONG，2.50%）" in digest
    assert "god_system LONG 2.50%" in digest
    assert "bigline SHORT 1.10%" in digest


def test_resolve_episode_title_uses_git_commit_and_fallbacks(tmp_path):
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "t@example.com"], check=True)
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    script_file = docs_dir / "script_us.txt"
    script_file.write_text("hello", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "docs/script_us.txt"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "commit",
            "-q",
            "-m",
            "podcast script: TriLine 早報 2026-12-04｜美股盤後分析與台股開盤前策略",
        ],
        check=True,
    )

    assert (
        pd_module.resolve_episode_title("20261205", "us", repo_dir=str(tmp_path))
        == "TriLine 早報 2026-12-04｜美股盤後分析與台股開盤前策略"
    )
    assert (
        pd_module.resolve_episode_title("20261204", "tw", repo_dir=str(tmp_path))
        == "TriLine 晚報 2026-12-04｜台股盤後分析與美股開盤前策略"
    )


def test_build_episode_description_uses_full_script_without_test_banner():
    desc = pd_module.build_episode_description("今天台股收盤 40963.46 點。", mode="tw")
    assert desc.startswith("今天台股收盤 40963.46 點。")
    assert "(測試階段)" not in desc
    assert "https://timhun.github.io/daily-podcast-stk/rss/podcast.xml" in desc
    assert "https://www.facebook.com/1132522409941861" in desc
    assert pd_module.build_episode_description("", mode="tw") == pd_module.FIXED_DESCRIPTION


def test_parse_existing_rss_deduplicates_and_prefers_rich_description(tmp_path):
    rss_path = tmp_path / "podcast.xml"
    rss_path.write_text(
        """<?xml version='1.0' encoding='UTF-8'?>
<rss version="2.0"><channel>
  <item>
    <title>Old</title>
    <description>(測試階段)舊簡介</description>
    <guid>https://example.com/ep1.mp3</guid>
    <enclosure url="https://example.com/ep1.mp3" length="100" type="audio/mpeg"/>
    <pubDate>Fri, 04 Dec 2026 00:00:00 +0800</pubDate>
  </item>
  <item>
    <title>New</title>
    <description>完整逐字稿內容</description>
    <guid>https://example.com/ep1.mp3</guid>
    <enclosure url="https://example.com/ep1.mp3" length="100" type="audio/mpeg"/>
    <pubDate>Fri, 04 Dec 2026 00:00:00 +0800</pubDate>
  </item>
</channel></rss>
""",
        encoding="utf-8",
    )
    entries = pd_module.parse_existing_rss(str(rss_path))
    assert len(entries) == 1
    assert entries[0]["title"] == "New"
    assert entries[0]["description"] == "完整逐字稿內容"


def test_generate_rss_syncs_title_transcript_and_deduplicates_reruns(tmp_path, monkeypatch):
    ep_root = tmp_path / "episodes"
    for folder, fname in [
        ("20261204_tw", "daily-podcast-stk-20261204_tw.mp3"),
        ("20261205_us", "daily-podcast-stk-20261205_us.mp3"),
    ]:
        d = ep_root / folder
        d.mkdir(parents=True)
        (d / fname).write_bytes(b"ID3test")

    rss_path = tmp_path / "rss" / "podcast.xml"
    monkeypatch.setattr(pd_module, "RSS_FILE", str(rss_path))
    monkeypatch.setitem(pd_module.config["data_paths"], "podcast", str(ep_root))
    monkeypatch.setattr(pd_module, "upload_rss", lambda p: f"https://b2.test/{p}")
    monkeypatch.setattr(pd_module, "WebClient", None)
    monkeypatch.setattr(
        pd_module,
        "resolve_episode_title",
        lambda date, mode, script="", repo_dir=None: (
            "TriLine 晚報 2026-12-04｜台股盤後分析與美股開盤前策略"
            if mode == "tw"
            else "TriLine 早報 2026-12-04｜美股盤後分析與台股開盤前策略"
        ),
    )

    pd_module.generate_rss("20261204", "tw", "台股完整逐字稿", "https://b2.test/20261204_tw.mp3")
    pd_module.generate_rss("20261205", "us", "美股完整逐字稿 v1", "https://b2.test/20261205_us.mp3")
    # Re-run same US episode with updated script — must replace cleanly without duplicate
    pd_module.generate_rss("20261205", "us", "美股完整逐字稿 v2", "https://b2.test/20261205_us.mp3")

    tree = ET.parse(rss_path)
    items = tree.getroot().find("channel").findall("item")
    assert len(items) == 2
    assert items[0].findtext("title") == "TriLine 早報 2026-12-04｜美股盤後分析與台股開盤前策略"
    assert "美股完整逐字稿 v2" in items[0].findtext("description")
    assert "(測試階段)" not in items[0].findtext("description")
    content_el = items[0].find("{http://purl.org/rss/1.0/modules/content/}encoded")
    assert content_el is not None and "美股完整逐字稿 v2" in content_el.text
    assert items[1].findtext("title") == "TriLine 晚報 2026-12-04｜台股盤後分析與美股開盤前策略"
