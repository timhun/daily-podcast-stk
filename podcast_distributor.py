import os
import datetime
import subprocess
import pytz
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
try:
    from mutagen.mp3 import MP3
except Exception:
    MP3 = None
from feedgen.feed import FeedGenerator
from loguru import logger
import json
try:
    from cloud_manager import upload_rss
except Exception:
    upload_rss = None
try:
    from slack_sdk import WebClient
except Exception:
    WebClient = None
import pandas as pd  # 新增：用於計算報酬

# 載入 config.json
with open('config.json', 'r', encoding='utf-8') as f:
    config = json.load(f)

# 設置日誌
logger.add(config['logging']['file'], rotation=config['logging']['rotation'])

# 基本常數
B2_BASE = f"https://f005.backblazeb2.com/file/{config['b2_podcast_prefix']}"
RSS_FILE = config['data_paths']['rss']
COVER_URL = "https://timhun.github.io/daily-podcast-stk/img/cover.jpg"
ITUNES_DURATION_TAG = "{http://www.itunes.com/dtds/podcast-1.0.dtd}duration"

CHANNEL_FOOTER = """▶️ YouTube 頻道：https://youtube.com/channel/UC1yYPJ_S8lyEOkeACsX2-SQ
🎧 Podcast RSS：https://timhun.github.io/daily-podcast-stk/rss/podcast.xml
📘 Facebook 粉專：幫幫忙談財經（https://www.facebook.com/1132522409941861）
📮 主持人：幫幫忙（每日美股開盤前／台股收盤後雙時段更新）
⚠️ 本系統為獨立研發之研究工具，所有輸出僅供個人研究參考，不構成投資建議。"""

FIXED_DESCRIPTION = """(測試階段)一個適合上班族在最短時間做短線交易策略的節目!
每集節目由涵蓋最新市場數據與 AI 趨勢，專注市值型ETF短線交易策略(因為你沒有無限資金可以東買買西買買，更沒有時間研究個股)！
\n\n讓你在 3 分鐘內快速掌握大盤動向，以獨家研製的短線大盤多空走向，
提供美股每日(SPY,QQQ)的交易策略(喜歡波動小的選SPY/QQQ,波動大的TQQQ/SOXL)。\n\n
提供台股每日(0050或00631L)的交易策略(喜歡波動小的選0050,波動大的00631L)。
\n\n
🔔 訂閱 Apple Podcasts 或 Spotify，掌握每日雙時段更新。掌握每日美股、台股、AI工具與新創投資機會！\n\n
📮 主持人：幫幫忙  \n\n  YT頻道\n 幫幫忙 \n\n https://youtube.com/channel/UC1yYPJ_S8lyEOkeACsX2-SQ?si=DdbwhP6G_vVf_Fv5"""


def _format_iso_date(date: str) -> str:
    """將 YYYYMMDD 轉成 YYYY-MM-DD；其他格式原樣返回。"""
    clean = str(date or "").strip()
    if len(clean) == 8 and clean.isdigit():
        return f"{clean[:4]}-{clean[4:6]}-{clean[6:8]}"
    return clean


def resolve_episode_title(date: str, mode: str, script: str = "", repo_dir: str | None = None) -> str:
    """從 docs/script_{mode}.txt 的最新 commit 取得與 YouTube/FB 一致的集數標題。"""
    target_repo = repo_dir or os.path.dirname(os.path.abspath(__file__))
    script_rel = f"docs/script_{mode}.txt"
    try:
        completed = subprocess.run(
            ["git", "-C", target_repo, "log", "-1", "--format=%s", "--", script_rel],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if completed.returncode == 0:
            subject = completed.stdout.strip()
            prefix = "podcast script: "
            if subject.startswith(prefix):
                resolved = subject[len(prefix):].strip()
                if resolved:
                    return resolved
    except Exception as exc:
        logger.warning(f"⚠️ 無法從 git log 取得集數標題（{script_rel}）：{exc}")

    iso_date = _format_iso_date(date)
    if mode == "us":
        return f"TriLine 早報 {iso_date}｜美股盤後分析與台股開盤前策略"
    if mode == "tw":
        return f"TriLine 晚報 {iso_date}｜台股盤後分析與美股開盤前策略"
    return f"幫幫忙每日投資快報 - {mode}（{date}_{mode}）"


def build_episode_description(script: str, mode: str = "") -> str:
    """組合當集完整逐字稿與頻道資訊頁尾；無逐字稿時退回預設簡介。"""
    clean_script = (script or "").strip()
    if clean_script:
        return f"{clean_script}\n\n{CHANNEL_FOOTER}"
    return FIXED_DESCRIPTION


def summarize_symbol_strategy(symbol, result):
    """抽取單一標的的策略摘要與對戰明細。"""
    if not isinstance(result, dict):
        return None
    best_info = dict(result.get('best') or {})
    best_name = best_info.get('name') or result.get('strategy') or 'N/A'
    best_signals = best_info.get('signals') or result.get('signals', {})
    best_position = best_signals.get('position', 'NEUTRAL')
    best_return = best_info.get('expected_return', result.get('expected_return', 0.0))
    chart_url = best_info.get('chart_url')  # 提取圖表 URL

    strategy_lines = []
    for strat_name, strat in sorted((result.get('strategies') or {}).items()):
        position = strat.get('signals', {}).get('position', 'NEUTRAL')
        expected = strat.get('expected_return', 0.0)
        strategy_lines.append(f"{strat_name} {position} {expected:.2f}%")

    detail = "｜".join(strategy_lines)
    return {
        "symbol": symbol,
        "best_name": best_name,
        "best_position": best_position,
        "best_return": best_return,
        "detail": detail,
        "chart_url": chart_url  # 在返回的字典中包含 URL
    }


def build_strategy_digest(strategy_results, mode=None):
    """生成跨策略的摘要文字，供 RSS 或 UI 顯示。"""
    if not strategy_results:
        return ""
    lines = []
    for symbol in sorted(strategy_results.keys()):
        summary = summarize_symbol_strategy(symbol, strategy_results.get(symbol))
        if not summary:
            continue
        headline = (
            f"{summary['symbol']} 最佳 {summary['best_name']}（{summary['best_position']}，"
            f"{summary['best_return']:.2f}%）"
        )
        if summary["detail"]:
            headline = f"{headline}｜{summary['detail']}"
        if summary["chart_url"]:
            headline = f"{headline}\n圖表: {summary['chart_url']}"  # 附加圖表 URL
        lines.append(headline)
    return "\n".join(lines)


def _is_boilerplate_description(desc: str) -> bool:
    """判斷描述是否為舊版固定測試文案。"""
    text = (desc or "").strip()
    return not text or "(測試階段)" in text or text == FIXED_DESCRIPTION.strip()


def _parse_pub_date(pub_str: str) -> datetime.datetime:
    """解析 RSS pubDate 成可排序的 UTC datetime。"""
    try:
        dt = parsedate_to_datetime((pub_str or "").strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except Exception:
        return datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)


def parse_existing_rss(rss_path):
    """解析既有 RSS 並依 guid / enclosure_url 去重。"""
    by_key = {}
    if os.path.exists(rss_path):
        try:
            tree = ET.parse(rss_path)
            root = tree.getroot()
            channel = root.find('channel')
            if channel is None:
                return []
            for item in channel.findall('item'):
                enc_el = item.find('enclosure')
                enc_url = enc_el.get('url', '').strip() if enc_el is not None else ''
                enc_len = enc_el.get('length', '0') if enc_el is not None else '0'
                enc_type = enc_el.get('type', 'audio/mpeg') if enc_el is not None else 'audio/mpeg'
                guid_el = item.find('guid')
                guid = (guid_el.text or '').strip() if guid_el is not None else ''
                canonical_guid = guid or enc_url
                if not canonical_guid:
                    continue
                title_el = item.find('title')
                desc_el = item.find('description')
                pub_el = item.find('pubDate')
                dur_el = item.find(ITUNES_DURATION_TAG)
                entry = {
                    'title': (title_el.text or '') if title_el is not None else '',
                    'description': (desc_el.text or '') if desc_el is not None else '',
                    'enclosure_url': enc_url or canonical_guid,
                    'enclosure_length': enc_len or '0',
                    'enclosure_type': enc_type or 'audio/mpeg',
                    'pubDate': (pub_el.text or '') if pub_el is not None else '',
                    'guid': canonical_guid,
                    'duration': (dur_el.text or '').strip() if dur_el is not None else '',
                }
                existing = by_key.get(canonical_guid)
                if existing is None:
                    by_key[canonical_guid] = entry
                else:
                    new_rich = not _is_boilerplate_description(entry['description'])
                    old_rich = not _is_boilerplate_description(existing['description'])
                    if (new_rich and not old_rich) or (
                        new_rich == old_rich
                        and len(entry['description']) > len(existing['description'])
                    ):
                        by_key[canonical_guid] = entry
        except ET.ParseError as e:
            logger.warning(f"RSS 解析錯誤: {e}，重新創建 RSS。")
    return list(by_key.values())


def create_feed_generator():
    """建立並設定共用 FeedGenerator 頻道中繼資料。"""
    fg = FeedGenerator()
    fg.load_extension("podcast")
    fg.id("https://timhun.github.io/daily-podcast-stk")
    fg.title("幫幫忙說AI投資")
    fg.author({"name": "幫幫忙AI投資腦", "email": "bbm2330pub@gmail.com"})
    fg.link(href="https://timhun.github.io/daily-podcast-stk", rel="alternate")
    fg.language("zh-TW")
    fg.description("掌握美股台股、科技、AI 與投資機會，每日兩集！")
    fg.logo(COVER_URL)
    fg.link(href=f"{B2_BASE}/podcast.xml", rel="self")
    fg.podcast.itunes_category("Business", "Investing")
    fg.podcast.itunes_image(COVER_URL)
    fg.podcast.itunes_explicit("no")
    fg.podcast.itunes_author("幫幫忙AI投資腦")
    fg.podcast.itunes_owner(name="幫幫忙AI投資腦", email="tim.oneway@gmail.com")
    return fg


def _add_feed_entry(fg, entry):
    """將一筆正規化集數寫入 FeedGenerator。"""
    desc = entry.get('description') or ''
    guid = entry.get('guid') or entry.get('enclosure_url') or ''
    fe = fg.add_entry()
    fe.title(entry.get('title') or '')
    fe.description(desc)
    if desc:
        fe.content(desc, type="CDATA")
        fe.podcast.itunes_summary(desc[:500])
    fe.enclosure(
        entry.get('enclosure_url') or guid,
        str(entry.get('enclosure_length') or '0'),
        entry.get('enclosure_type') or 'audio/mpeg',
    )
    if entry.get('pubDate'):
        fe.pubDate(entry['pubDate'])
    if entry.get('duration'):
        fe.podcast.itunes_duration(entry['duration'])
    fe.guid(guid, permalink=False)
    return fe


def generate_rss(date, mode, script, audio_url, strategy_results=None):
    strategy_results = strategy_results or {}
    fg = create_feed_generator()

    # 讀取既有集數、去重並排除本集 URL（feedgen 會把最後加入的放最前面，故反序匯入舊集數）
    existing_entries = [
        entry for entry in parse_existing_rss(RSS_FILE)
        if entry.get('guid') != audio_url and entry.get('enclosure_url') != audio_url
    ]
    for entry in reversed(existing_entries):
        _add_feed_entry(fg, entry)

    # 查找最新集數資料夾
    episodes_dir = config['data_paths']['podcast']
    folder = f"{date}_{mode}"
    base_path = os.path.join(episodes_dir, folder)
    audio_filename = f"daily-podcast-stk-{date}_{mode}.mp3"
    audio = os.path.join(base_path, audio_filename)

    if not os.path.exists(audio):
        logger.error(f"⚠️ 找不到音頻檔案：{audio}")
        raise FileNotFoundError(f"⚠️ 找不到音頻檔案：{audio}")

    # 提取音頻時長
    try:
        if MP3 is None:
            raise RuntimeError("mutagen not available")
        mp3 = MP3(audio)
        duration = int(mp3.info.length)
    except Exception as e:
        logger.warning(f"⚠️ 讀取 mp3 時長失敗：{e}")
        duration = None

    # 設置發布日期、同步標題與完整逐字稿描述
    tz = pytz.timezone("Asia/Taipei")
    pub_date = tz.localize(datetime.datetime.strptime(date, "%Y%m%d"))
    title = resolve_episode_title(date, mode, script)
    full_description = build_episode_description(script, mode)

    # 新增本集（最後加入會排在 RSS 最上方）
    _add_feed_entry(
        fg,
        {
            'title': title,
            'description': full_description,
            'enclosure_url': audio_url,
            'enclosure_length': str(os.path.getsize(audio)),
            'enclosure_type': 'audio/mpeg',
            'pubDate': pub_date,
            'guid': audio_url,
            'duration': str(datetime.timedelta(seconds=duration)) if duration else '',
        },
    )

    # 輸出 RSS
    try:
        os.makedirs(os.path.dirname(RSS_FILE), exist_ok=True)
        fg.rss_file(RSS_FILE)
        logger.info(f"✅ 已產生 RSS Feed：{RSS_FILE}")
        if upload_rss is None:
            raise RuntimeError("upload_rss not available")
        rss_url = upload_rss(RSS_FILE)
        logger.info(f"RSS 上傳至 B2: {rss_url}")
        if WebClient is not None:
            notify_slack_enhanced(strategy_results, mode)
        else:
            logger.warning("Slack SDK not available; skipping Slack notification.")
    except Exception as e:
        logger.error(f"⚠️ 產生 RSS 檔案失敗: {e}")
        raise IOError(f"⚠️ 產生 RSS 檔案失敗: {e}")

def notify_slack_simple(date, mode, audio_url):  # 原notify_slack，重命名
    try:
        if WebClient is None:
            raise RuntimeError("Slack SDK not available")
        client = WebClient(token=os.getenv('SLACK_BOT_TOKEN'))
        message = f"New {mode.upper()} podcast episode for {date} is ready! Audio: {audio_url}"
        client.chat_postMessage(channel=os.getenv('SLACK_CHANNEL'), text=message)
        logger.info(f"已發送 Slack 通知，{mode} 版 {date} 集數")
        print(f"已發送 Slack 通知，{mode} 版 {date} 集數")
    
    except Exception as e:
        logger.error(f"Slack 通知失敗：{str(e)}")
        raise

def notify_slack_enhanced(strategy_results, mode):
    """增強Slack通知：動態生成指定格式"""
    try:
        if WebClient is None:
            raise RuntimeError("Slack SDK not available")
        client = WebClient(token=os.getenv('SLACK_BOT_TOKEN'))
        
        # 日期格式
        TW_TZ = pytz.timezone("Asia/Taipei")
        today = datetime.datetime.now(TW_TZ)
        weekday_ch = ['一', '二', '三', '四', '五', '六', '日'][today.weekday()]
        date_str = f"{today.year}/{today.month:02d}/{today.day:02d}（{weekday_ch}）"
        
        # 提取QQQ和0050結果
        qqq_symbol = 'QQQ' if mode == 'us' else None
        tw_symbol = '0050.TW' if mode == 'tw' else None
        
        # QQQ部分 (us模式)
        qqq_summary = summarize_symbol_strategy(qqq_symbol, strategy_results.get(qqq_symbol)) if qqq_symbol else None
        qqq_position = strategy_results.get(qqq_symbol, {}).get('signals', {}).get('position', 'NEUTRAL') if qqq_symbol else 'NEUTRAL'
        qqq_action = {'LONG': '買入', 'NEUTRAL': '持有', 'SHORT': '賣出'}.get(qqq_position, '持有')
        qqq_yesterday_return = calculate_yesterday_return('QQQ')  # 函數計算
        qqq_position_suggest = "加倉至 90%" if strategy_results.get(qqq_symbol, {}).get('expected_return', 0) > 0.1 else "持倉 70%"
        qqq_best_line = (
            f"最佳策略：{qqq_summary['best_name']}（{qqq_summary['best_position']}，{qqq_summary['best_return']:.2f}%）"
            if qqq_summary else "最佳策略：暫無資料"
        )
        qqq_detail_line = (
            f"策略對戰：{qqq_summary['detail']}" if qqq_summary and qqq_summary["detail"] else "策略對戰：暫無資料"
        )
        qqq_chart_line = f"策略圖表：{qqq_summary['chart_url']}" if qqq_summary and qqq_summary.get('chart_url') else ""
        
        # 0050部分 (tw模式)
        tw_summary = summarize_symbol_strategy(tw_symbol, strategy_results.get(tw_symbol)) if tw_symbol else None
        tw_position = strategy_results.get(tw_symbol, {}).get('signals', {}).get('position', 'NEUTRAL') if tw_symbol else 'NEUTRAL'
        tw_action = {'LONG': '買入', 'NEUTRAL': '持有', 'SHORT': '賣出'}.get(tw_position, '持有')
        tw_yesterday_return = calculate_yesterday_return('0050.TW')
        tw_position_suggest = "持倉 70%" if strategy_results.get(tw_symbol, {}).get('expected_return', 0) < 0.1 else "加倉至 90%"
        tw_best_line = (
            f"最佳策略：{tw_summary['best_name']}（{tw_summary['best_position']}，{tw_summary['best_return']:.2f}%）"
            if tw_summary else "最佳策略：暫無資料"
        )
        tw_detail_line = (
            f"策略對戰：{tw_summary['detail']}" if tw_summary and tw_summary["detail"] else "策略對戰：暫無資料"
        )
        tw_chart_line = f"策略圖表：{tw_summary['chart_url']}" if tw_summary and tw_summary.get('chart_url') else ""
        
        message = f"""🗓 日期：{date_str}

🔹【QQQ 策略】
{qqq_best_line}
{qqq_detail_line}
{qqq_chart_line}
當前操作：模擬{qqq_action}
昨日報酬：{qqq_yesterday_return:+.2f}%

🔹【0050 策略】
{tw_best_line}
{tw_detail_line}
{tw_chart_line}
當前操作：模擬{tw_action}
昨日報酬：{tw_yesterday_return:+.2f}%

📈 模擬倉位變動建議（僅供參考）：
QQQ：{qqq_position_suggest}
0050：{tw_position_suggest}"""
        
        client.chat_postMessage(channel=os.getenv('SLACK_CHANNEL'), text=message)
        logger.info(f"已發送增強 Slack 通知，{mode} 版 {date_str}")
        print(f"已發送增強 Slack 通知，{mode} 版 {date_str}")
    
    except Exception as e:
        logger.error(f"增強 Slack 通知失敗：{str(e)}")
        raise

def calculate_yesterday_return(symbol):
    """計算昨日報酬：從CSV最後兩日close計算"""
    try:
        file_path = f"{config['data_paths']['market']}/daily_{symbol.replace('^', '').replace('.', '_').replace('-', '_')}.csv"
        if os.path.exists(file_path):
            df = pd.read_csv(file_path)
            df['date'] = pd.to_datetime(df['date'])
            df = df.sort_values('date')
            if len(df) >= 2:
                return ((df['close'].iloc[-1] - df['close'].iloc[-2]) / df['close'].iloc[-2]) * 100
        return 0.0
    except Exception as e:
        logger.error(f"計算 {symbol} 昨日報酬失敗: {e}")
        return 0.0

if __name__ == "__main__":
    date = datetime.datetime.now(pytz.timezone("Asia/Taipei")).strftime("%Y%m%d")
    mode = os.getenv("PODCAST_MODE", "tw").lower()
    script_path = f"{config['data_paths']['podcast']}/{date}_{mode}/daily-podcast-stk-{date}_{mode}.txt"
    audio_url = f"{B2_BASE}/daily-podcast-stk-{date}_{mode}.mp3"
    with open(script_path, 'r', encoding='utf-8') as f:
        script = f.read().strip()
    generate_rss(date, mode, script, audio_url)
