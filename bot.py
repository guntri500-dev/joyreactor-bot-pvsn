import base64
import json
import os
import re
import subprocess
import time
from datetime import datetime
import requests
import yt_dlp
from curl_cffi import requests as cffi_requests

# === НАСТРОЙКИ БОТА ===
HISTORY_FILE = "posted_ids.json"
MAX_DURATION = 600        # Максимум 10 минут (600 секунд)
TARGET_SIZE_MB = 23.0     # Целевой размер сжатия видео (под лимит 25 МБ)
TOP_COUNT = 12            # Сколько постов отправлять за один раз
MIN_RATING = 35           # Основной порог рейтинга поста
FALLBACK_RATING = 10      # Запасной порог рейтинга (если хороших постов мало)
MAX_AGE_HOURS = 168       # За последние 7 дней (168 часов)
WEBHOOK_URL = os.environ.get("LOLKA_WEBHOOK_URL")

# Черный список запрещенных слов и тегов
BANNED_KEYWORDS = [
    "nsfw", "эротика", "18+", "pron", "порно", "секс", "сиськи", "попа", "жопа", "ню", "nude",
    "хентай", "hentai", "ecchi", "этти", "rule 34", "rule34", "r34", "ахегао", "ahegao",
    "лоли", "loli", "лоликон", "lolicon", "футанари", "futanari", "яой", "yaoi", "юри", "yuri",
    "furry", "фурри", "bdsm", "бдсм", "fetish", "фетиш", "boobs", "ass", "pussy", "dick", "penis",
    "политота", "политика", "politics", "война", "war", "сво", "украина", "ukraine",
    "россия", "путин", "зеленский", "навальный", "выборы", "митинг", "протест",
    "муслим", "мусульманин", "мусульмане", "ислам", "muslim", "islam", "аллах", "коран",
    "религия", "церковь", "христианство", "иудаизм", "мечеть", "джихад", "теракт",
    "жесть", "расчлененка", "gore", "кровь", "смерть", "труп", "убийство", "авария", "дтп",
    "насилие", "драка", "избиение", "суицид", "самоубийство", "травма", "перелом",
    "роскомнадзор", "наркотики", "мефедрон", "закладки", "экстремизм", "терроризм",
    "свастика", "нацизм", "лгбт", "мерзость", "фу бля", "глисты", "паразиты", "гной", "рвота", "фекалии", "говно"
]

# Разделы JoyReactor, где ищем видео
YOUTUBE_SEARCH_TAGS = [
    "youtube", "видео", "игры", "музыка", "трейлер", "юмор", "кино",
    "geek", "анимация", "технологии", "космос", "мультфильмы",
    "видео со звуком", "наука", "фэндомы", "аниме"
]


def get_base_url():
    return "https:" + "/" + "/" + "joyreactor.cc"


def get_api_url():
    return "https:" + "/" + "/" + "api.joyreactor.cc/graphql"


def get_yt_watch_url(video_id):
    host = ".".join(["www", "youtube", "com"])
    return f"https://{host}/watch?v={video_id}"


def decode_relay_id(relay_id):
    s = str(relay_id or "").strip()
    if s.isdigit():
        return s
    try:
        padded = s + "=" * ((4 - len(s) % 4) % 4)
        decoded = base64.b64decode(padded).decode("utf-8", errors="ignore")
        if ":" in decoded:
            return decoded.split(":")[-1].strip()
    except Exception:
        pass
    return s


def build_session():
    session = cffi_requests.Session(impersonate="chrome")
    session.headers.update({
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "Origin": get_base_url(),
        "Referer": get_base_url() + "/best",
    })
    return session


def load_history():
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history[-1500:], f, ensure_ascii=False, indent=2)


def is_clean_post(tags, text):
    lower_tags = [t.lower() for t in tags]
    full_text_lower = (" ".join(tags) + " " + text).lower()

    for bad in BANNED_KEYWORDS:
        escaped = re.escape(bad)
        in_tags = any(tag == bad or bad in re.split(r"[\s,.-]+", tag) for tag in lower_tags)
        word_regex = re.compile(rf"(^|[^а-яёa-z0-9]){escaped}([^а-яёa-z0-9]|$)", re.IGNORECASE)
        if in_tags or word_regex.search(full_text_lower):
            return False
    return True


def clean_post_text(raw_text):
    text = str(raw_text or "")
    text = re.sub(r"&attribute_insert_\d+&", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</p>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'")
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    return text


def clean_joyreactor_noise(raw_text):
    """Убирает бесполезные подписи вроде 'И с субтитрами' или 'Со звуком'."""
    if not raw_text:
        return ""
    cleaned = re.sub(r"https?://\S+", "", str(raw_text), flags=re.IGNORECASE)
    cleaned = re.sub(r"^(и\s+)?с\s+субтитрами[:!.]*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^(смотреть\s+)?со\s+звуком[:!.]*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^оригинал[:!.]*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned if len(cleaned) >= 15 else ""


def truncate_text(text, max_len):
    s = str(text or "").strip()
    if len(s) <= max_len:
        return s
    return re.sub(r"\s+\S*$", "", s[:max_len]) + "..."


def extract_youtube_video_id(attributes, raw_text):
    for attr in (attributes or []):
        if not attr:
            continue
        if attr.get("type") == "YOUTUBE" and attr.get("value"):
            val = str(attr.get("value")).strip()
            if re.match(r"^[a-zA-Z0-9_-]{11}$", val):
                return val
            m = re.search(r"(?:v=|youtu\.be/|embed/|shorts/)([a-zA-Z0-9_-]{11})", val)
            if m:
                return m.group(1)

    text_str = str(raw_text or "")
    m_text = re.search(
        r"(?:youtube\.com/(?:watch\?v=|embed/|shorts/)|youtu\.be/)([a-zA-Z0-9_-]{11})",
        text_str,
        re.IGNORECASE,
    )
    if m_text:
        return m_text.group(1)

    return ""


def fetch_youtube_metadata_fast(video_id):
    """Быстро узнает название и канал ролика без запуска тяжелого скачивателя."""
    result = {"title": "", "channel": ""}
    host = ".".join(["www", "youtube", "com"])
    try:
        oembed_url = f"https://{host}/oembed?url=https://{host}/watch?v={video_id}&format=json"
        res = requests.get(oembed_url, timeout=10)
        if res.status_code == 200:
            data = res.json()
            result["title"] = str(data.get("title") or "").strip()
            result["channel"] = str(data.get("author_name") or "").strip()
    except Exception:
        pass
    return result


def fetch_best_youtube_posts(session, history):
    seen_ids = set(str(x) for x in history)
    base_url = get_base_url()
    api_url = get_api_url()

    post_fields = """
      id header text rating createdAt nsfw unsafe banned
      postTags { tag { name } }
      attributes {
        __typename
        ... on PostAttributeEmbed {
          type
          value
        }
      }
    """

    tag_blocks = []
    for idx, tag_name in enumerate(YOUTUBE_SEARCH_TAGS):
        tag_blocks.append(f"""
        t{idx}: tag(name: "{tag_name}") {{
          bestPager: postPager(type: BEST) {{ posts {{ {post_fields} }} }}
          goodPager: postPager(type: GOOD) {{ posts {{ {post_fields} }} }}
        }}
        """)

    query = f"""
    query {{
      mainTag: tag(name: null) {{
        bestPager: postPager(type: BEST) {{ posts {{ {post_fields} }} }}
        goodPager: postPager(type: GOOD) {{ posts {{ {post_fields} }} }}
      }}
      {"".join(tag_blocks)}
    }}
    """

    resp = session.post(api_url, json={"query": query}, timeout=45)
    if resp.status_code != 200:
        print(f"Ошибка JoyReactor API: HTTP {resp.status_code}")
        return []

    data = resp.json()
    unique_posts = {}
    root_data = data.get("data") or {}
    for tag_obj in root_data.values():
        if not tag_obj:
            continue
        for pager_key in ("bestPager", "goodPager"):
            pager = tag_obj.get(pager_key) or {}
            for p in (pager.get("posts") or []):
                if p and p.get("id"):
                    pid = decode_relay_id(p["id"])
                    if pid not in unique_posts:
                        unique_posts[pid] = p

    print(f"Всего проверено уникальных постов: {len(unique_posts)}")

    primary_candidates = []
    fallback_candidates = []
    seen_yt_ids = set()
    now_ts = time.time()

    for post_id, post in unique_posts.items():
        if post_id in seen_ids:
            continue

        if post.get("nsfw") or post.get("unsafe") or post.get("banned"):
            continue

        created_at = post.get("createdAt")
        if created_at:
            try:
                dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                age_hours = (now_ts - dt.timestamp()) / 3600.0
                if age_hours > MAX_AGE_HOURS:
                    continue
            except Exception:
                pass

        yt_id = extract_youtube_video_id(post.get("attributes"), post.get("text"))
        if not yt_id or yt_id in seen_yt_ids:
            continue

        rating = float(post.get("rating") or 0.0)
        if rating < FALLBACK_RATING:
            continue

        raw_tags = [
            pt["tag"]["name"].strip()
            for pt in (post.get("postTags") or [])
            if pt and pt.get("tag") and pt["tag"].get("name")
        ]
        clean_text = clean_post_text(post.get("text"))
        header = clean_post_text(post.get("header"))

        if not is_clean_post(raw_tags, header + " " + clean_text):
            continue

        seen_yt_ids.add(yt_id)
        useful_desc = clean_joyreactor_noise(clean_text)
        clean_tags = [t for t in raw_tags if t.lower() not in ("youtube", "видео", "видео со звуком", "и с субтитрами")]
        title = header or truncate_text(useful_desc, 85) or ", ".join(clean_tags[:3]) or f"YouTube видео #{post_id}"

        item = {
            "id": post_id,
            "yt_id": yt_id,
            "yt_url": get_yt_watch_url(yt_id),
            "jr_url": f"{base_url}/post/{post_id}",
            "rating": rating,
            "title": title,
            "desc": truncate_text(useful_desc, 180),
            "tags": clean_tags[:3]
        }

        if rating >= MIN_RATING:
            primary_candidates.append(item)
        else:
            fallback_candidates.append(item)

    primary_candidates.sort(key=lambda x: x["rating"], reverse=True)
    fallback_candidates.sort(key=lambda x: x["rating"], reverse=True)

    return primary_candidates + fallback_candidates


def download_youtube_video(yt_url, output_path):
    """Скачивает видео через yt-dlp с автоматическим обходом защиты."""
    base_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "extractor_args": {
            "youtube": {
                "player_client": ["mweb", "web", "android_vr"],
            }
        },
    }

    try:
        with yt_dlp.YoutubeDL(base_opts) as ydl:
            info = ydl.extract_info(yt_url, download=False)
            duration = float(info.get("duration") or 0)

            if duration <= 0 or duration > MAX_DURATION:
                return False, duration

        dl_opts = {
            **base_opts,
            "format": "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best[height<=720]/best",
            "merge_output_format": "mp4",
            "outtmpl": output_path,
        }
        with yt_dlp.YoutubeDL(dl_opts) as ydl:
            ydl.download([yt_url])

        if os.path.exists(output_path) and os.path.getsize(output_path) > 20000:
            return True, duration
    except Exception as e:
        print(f"Не удалось скачать видео напрямую ({str(e)[:80]}...)")

    return False, 0.0


def compress_video_high_quality(input_path, output_path, duration):
    file_size_mb = os.path.getsize(input_path) / (1024 * 1024)
    if file_size_mb <= 24.0 and input_path.lower().endswith(".mp4"):
        os.rename(input_path, output_path)
        return

    audio_bitrate = 32
    target_total_bitrate = (TARGET_SIZE_MB * 8192) / max(duration, 1.0)
    video_bitrate = max(int(target_total_bitrate - audio_bitrate), 120)

    scale_filter = "scale='min(1280,iw)':-2" if duration <= 240 else "scale='min(960,iw)':-2"

    pass1 = [
        "ffmpeg", "-y", "-i", input_path,
        "-c:v", "libx264", "-preset", "slow", "-b:v", f"{video_bitrate}k",
        "-vf", scale_filter, "-pass", "1", "-an", "-f", "null", "/dev/null"
    ]
    pass2 = [
        "ffmpeg", "-y", "-i", input_path,
        "-c:v", "libx264", "-preset", "slow", "-b:v", f"{video_bitrate}k",
        "-maxrate", f"{int(video_bitrate * 1.3)}k", "-bufsize", f"{video_bitrate * 2}k",
        "-vf", scale_filter, "-pass", "2",
        "-c:a", "aac", "-ac", "1", "-b:a", f"{audio_bitrate}k",
        "-movflags", "+faststart", output_path
    ]
    subprocess.run(pass1, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(pass2, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def get_rank_badge(rank_index):
    if rank_index == 0:
        return "🥇 1 место"
    if rank_index == 1:
        return "🥈 2 место"
    if rank_index == 2:
        return "🥉 3 место"
    if rank_index < 10:
        return f"🔥 #{rank_index + 1}"
    return f"🎬 #{rank_index + 1}"


def send_video_to_lolka(file_path, text):
    if not WEBHOOK_URL:
        raise ValueError("Секрет LOLKA_WEBHOOK_URL не задан!")

    with open(file_path, "rb") as f:
        files = {"file": ("video.mp4", f, "video/mp4")}
        payload = {"content": text}
        resp = requests.post(WEBHOOK_URL, data=payload, files=files, timeout=180)
        resp.raise_for_status()


def send_fallback_card_to_lolka(item, yt_meta, rank_index):
    """Запасной вариант: отправляет красивую карточку с обложкой и ссылкой, если само видео скачать не вышло."""
    if not WEBHOOK_URL:
        raise ValueError("Секрет LOLKA_WEBHOOK_URL не задан!")

    badge = get_rank_badge(rank_index)
    title = yt_meta.get("title") or item["title"]
    channel = yt_meta.get("channel")
    thumb_host = ".".join(["i", "ytimg", "com"])

    desc_lines = []
    if channel:
        desc_lines.append(f"📺 Канал: **{channel}**")
    if item["desc"]:
        desc_lines.append(item["desc"])
    elif item["tags"]:
        desc_lines.append(f"🏷️ Тема: {', '.join(item['tags'])}")

    desc_lines.append("")
    desc_lines.append(f"⭐ **Рейтинг:** +{item['rating']:.0f}  •  💬 [Обсудить на JoyReactor]({item['jr_url']})")
    desc_lines.append(f"▶️ {item['yt_url']}")

    embed = {
        "title": f"{badge} — {truncate_text(title, 90)}",
        "url": item["yt_url"],
        "description": "\n".join(desc_lines),
        "color": 16744192 if rank_index < 10 else 5793266,
        "image": {"url": f"https://{thumb_host}/vi/{item['yt_id']}/hqdefault.jpg"}
    }

    payload = {
        "username": "JoyReactor YouTube Топ",
        "embeds": [embed]
    }
    resp = requests.post(WEBHOOK_URL, json=payload, timeout=30)
    resp.raise_for_status()


def main():
    session = build_session()
    history = load_history()

    print("Ищем Топ-12 лучших YouTube-видео за неделю на JoyReactor...")
    candidates = fetch_best_youtube_posts(session, history)
    print(f"Найдено подходящих постов: {len(candidates)}")

    sent_count = 0
    for item in candidates:
        if sent_count >= TOP_COUNT:
            break

        post_id = item["id"]
        raw_file = f"raw_{post_id}.mp4"
        final_file = f"final_{post_id}.mp4"
        badge = get_rank_badge(sent_count)

        try:
            print(f"[{sent_count + 1}/{TOP_COUNT}] Обрабатываем пост {post_id} (рейтинг +{item['rating']:.0f})...")
            yt_meta = fetch_youtube_metadata_fast(item["yt_id"])
            display_title = yt_meta.get("title") or item["title"]
            channel_str = f" ({yt_meta['channel']})" if yt_meta.get("channel") else ""

            ok, duration = download_youtube_video(item["yt_url"], raw_file)

            if ok:
                print(f"Сжимаем видео ({duration:.0f} сек)...")
                compress_video_high_quality(raw_file, final_file, duration)
                final_size = os.path.getsize(final_file) / (1024 * 1024)

                if final_size <= 24.5:
                    caption_parts = [f"{badge} — **{display_title}**{channel_str}"]
                    if item["desc"]:
                        caption_parts.append(item["desc"])
                    caption_parts.append(f"⭐ Рейтинг: +{item['rating']:.0f} | [Пост]({item['jr_url']}) | {item['yt_url']}")

                    send_video_to_lolka(final_file, "\n".join(caption_parts))
                    print(f"Пост {post_id} отправлен с видео ({final_size:.2f} МБ)!")
                else:
                    print(f"Видео слишком тяжелое ({final_size:.2f} МБ), отправляем карточку с обложкой...")
                    send_fallback_card_to_lolka(item, yt_meta, sent_count)
            else:
                print(f"Видео недоступно для скачивания (или длиннее 10 мин), отправляем красивую карточку с обложкой...")
                send_fallback_card_to_lolka(item, yt_meta, sent_count)

            history.append(post_id)
            save_history(history)
            sent_count += 1
            time.sleep(4)

        except Exception as e:
            print(f"Ошибка с постом {post_id}: {e}")
        finally:
            for f in (raw_file, final_file, "ffmpeg2pass-0.log", "ffmpeg2pass-0.log.mbtree"):
                if os.path.exists(f):
                    os.remove(f)

    print(f"Готово! Отправлено постов за запуск: {sent_count}")


if __name__ == "__main__":
    main()
