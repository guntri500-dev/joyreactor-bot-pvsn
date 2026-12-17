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

HISTORY_FILE = "posted_ids.json"
COOKIES_FILE = "cookies.txt"
MAX_DURATION = 600        # Максимум 10 минут (600 секунд)
TARGET_SIZE_MB = 23.0     # Целевой размер сжатия под лимит 25 МБ
TOP_COUNT = 12            # Топ-12 YouTube-видео за один раз
MAX_AGE_HOURS = 168       # За последние 7 дней (168 часов)
WEBHOOK_URL = os.environ.get("LOLKA_WEBHOOK_URL")

# Черный список запрещенных слов и тегов (в нижнем регистре)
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

# Разделы JoyReactor с YouTube-роликами
YOUTUBE_SEARCH_TAGS = [
    "youtube",
    "видео",
    "игры",
    "музыка",
    "трейлер",
    "юмор",
    "кино",
    "geek",
    "анимация",
    "технологии",
    "космос",
    "мультфильмы",
    "видео со звуком",
    "наука",
    "фэндомы",
    "аниме"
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
        json.dump(history, f, ensure_ascii=False, indent=2)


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
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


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


def fetch_best_youtube_posts(session, history):
    seen_ids = set(str(x) for x in history)
    base_url = get_base_url()
    api_url = get_api_url()

    post_fields = """
      id
      header
      text
      rating
      createdAt
      nsfw
      unsafe
      banned
      postTags {
        tag {
          name
        }
      }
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
        print(f"Ошибка GraphQL API: HTTP {resp.status_code} {resp.text[:300]}")
        return []

    data = resp.json()
    if "errors" in data:
        print(f"Ошибки в ответе GraphQL: {data['errors']}")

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

    print(f"Всего уникальных постов получено из GraphQL: {len(unique_posts)}")

    candidates = []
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

        raw_tags = [
            pt["tag"]["name"].strip()
            for pt in (post.get("postTags") or [])
            if pt and pt.get("tag") and pt["tag"].get("name")
        ]
        clean_text = clean_post_text(post.get("text"))
        header = clean_post_text(post.get("header"))

        if not is_clean_post(raw_tags, header + " " + clean_text):
            print(f"Пост {post_id} отсеян фильтром тегов/слов.")
            continue

        seen_yt_ids.add(yt_id)
        title = header or clean_text[:110] or ", ".join(raw_tags[:4]) or f"YouTube видео #{post_id}"
        rating = float(post.get("rating") or 0.0)

        candidates.append({
            "id": post_id,
            "yt_id": yt_id,
            "yt_url": get_yt_watch_url(yt_id),
            "jr_url": f"{base_url}/post/{post_id}",
            "rating": rating,
            "title": title,
        })

    candidates.sort(key=lambda x: x["rating"], reverse=True)
    return candidates


def download_via_cobalt_fallback(yt_url, output_path):
    """Резервное скачивание через открытые API-шлюзы Cobalt, если YouTube заблокировал IP GitHub."""
    cobalt_instances = [
        "https://api.cobalt.tools/",
        "https://cobalt-api.kwiatekmiki.com/",
        "https://cobalt-backend.canine.tools/",
    ]
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    }
    payload = {
        "url": yt_url,
        "videoQuality": "720",
        "filenameStyle": "basic",
    }

    for api_endpoint in cobalt_instances:
        try:
            r = requests.post(api_endpoint, json=payload, headers=headers, timeout=25)
            if r.status_code == 200:
                data = r.json()
                dl_url = data.get("url")
                if dl_url:
                    vid_res = requests.get(dl_url, stream=True, timeout=180)
                    if vid_res.status_code == 200:
                        with open(output_path, "wb") as f:
                            for chunk in vid_res.iter_content(chunk_size=65536):
                                if chunk:
                                    f.write(chunk)
                        if os.path.exists(output_path) and os.path.getsize(output_path) > 20000:
                            return True
        except Exception:
            continue
    return False


def get_duration(file_path):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", file_path
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    try:
        return float(res.stdout.strip())
    except ValueError:
        return 0.0


def download_youtube_video(yt_url, output_path):
    """Скачивает видео через yt-dlp (мобильные/TV клиенты в обход бот-проверки) + резервный Cobalt."""
    base_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "extractor_args": {
            "youtube": {
                "player_client": ["android_vr", "tv_embedded", "ios", "mweb"],
                "player_skip": ["webpage", "configs"],
            }
        },
    }
    if os.path.exists(COOKIES_FILE):
        base_opts["cookiefile"] = COOKIES_FILE

    yt_title = ""
    # 1. Пробуем yt-dlp с мобильными и TV клиентами (они не требуют PoToken / авторизации на большинстве видео)
    try:
        with yt_dlp.YoutubeDL(base_opts) as ydl:
            info = ydl.extract_info(yt_url, download=False)
            duration = float(info.get("duration") or 0)
            yt_title = str(info.get("title") or "").strip()

            if duration <= 0 or duration > MAX_DURATION:
                return False, duration, yt_title

        dl_opts = {
            **base_opts,
            "format": "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best[height<=720]/best",
            "merge_output_format": "mp4",
            "outtmpl": output_path,
        }
        with yt_dlp.YoutubeDL(dl_opts) as ydl:
            ydl.download([yt_url])

        if os.path.exists(output_path) and os.path.getsize(output_path) > 20000:
            return True, duration, yt_title
    except Exception as e:
        print(f"yt-dlp не смог напрямую ({str(e)[:90]}...), пробуем резервный шлюз...")

    # 2. Резервный вариант через Cobalt API
    if download_via_cobalt_fallback(yt_url, output_path):
        duration = get_duration(output_path)
        if 0 < duration <= MAX_DURATION:
            return True, duration, yt_title
        if os.path.exists(output_path):
            os.remove(output_path)

    return False, 0.0, yt_title


def compress_video_high_quality(input_path, output_path, duration):
    file_size_mb = os.path.getsize(input_path) / (1024 * 1024)
    if file_size_mb <= 24.0 and input_path.lower().endswith(".mp4"):
        os.rename(input_path, output_path)
        return

    # Сильно урезаем звук (моно 32 кбит/с), отдавая максимум битрейта картинке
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


def send_to_lolka(file_path, text):
    if not WEBHOOK_URL:
        raise ValueError("Секрет LOLKA_WEBHOOK_URL не задан!")

    with open(file_path, "rb") as f:
        files = {"file": ("video.mp4", f, "video/mp4")}
        payload = {"content": text}
        resp = requests.post(WEBHOOK_URL, data=payload, files=files, timeout=180)
        resp.raise_for_status()


def main():
    session = build_session()
    history = load_history()

    print("Ищем Топ-12 YouTube-видео за неделю на JoyReactor...")
    candidates = fetch_best_youtube_posts(session, history)
    print(f"Найдено чистых YouTube-кандидатов за неделю: {len(candidates)}")

    sent_count = 0
    for item in candidates:
        if sent_count >= TOP_COUNT:
            break

        post_id = item["id"]
        raw_file = f"raw_{post_id}.mp4"
        final_file = f"final_{post_id}.mp4"

        try:
            print(f"[{sent_count + 1}/{TOP_COUNT}] Проверяем YouTube-пост {post_id} (рейтинг +{item['rating']:.0f}): {item['yt_url']}")
            ok, duration, yt_title = download_youtube_video(item["yt_url"], raw_file)

            if not ok:
                print(f"Пост {post_id} пропущен (длительность > {MAX_DURATION} сек или YouTube заблокировал скачивание).")
                continue

            print(f"Сжимаем ролик ({duration:.0f} сек) в 2 прохода...")
            compress_video_high_quality(raw_file, final_file, duration)

            final_size = os.path.getsize(final_file) / (1024 * 1024)
            if final_size > 24.5:
                print(f"Пост {post_id} слишком тяжелый после сжатия ({final_size:.2f} МБ), пропускаем.")
                continue

            display_title = yt_title or item["title"]
            caption = f"**{display_title}**\n⭐ Рейтинг: +{item['rating']:.0f} | [Пост]({item['jr_url']}) | {item['yt_url']}"
            send_to_lolka(final_file, caption)
            print(f"Пост {post_id} успешно отправлен в Лолку ({final_size:.2f} МБ)!")

            history.append(post_id)
            save_history(history)
            sent_count += 1
            time.sleep(5)

        except Exception as e:
            print(f"Ошибка при обработке поста {post_id}: {e}")
        finally:
            for f in (raw_file, final_file, "ffmpeg2pass-0.log", "ffmpeg2pass-0.log.mbtree"):
                if os.path.exists(f):
                    os.remove(f)

    print(f"Готово! Всего отправлено YouTube-видео за запуск: {sent_count}")


if __name__ == "__main__":
    main()
